"""HTTP client for Jira Data Center's REST v2, with a personal access token as a Bearer header.

Every request goes to the connection's base URL, which keeps any context path Jira sits under
(`https://example.com/jira`), and to one of two places below it: the REST API, `/rest/api/2/`,
or an attachment's content, `/secure/attachment/`. A path that could leave either is refused
before any call, and redirects are not followed, so the token never reaches anything else. TLS
trusts the system's authorities plus any the connection pasted, for a Jira behind a private one.

An error carries the status and Jira's own words for it (`errorMessages` and `errors`), never a
header and never a body that is not Jira's JSON. Jira answers a refused token with an HTML page,
and a page may quote the request, so neither the token nor the page appears in one.

A 429, or a 503 with `Retry-After`, holds the client: `backoff_until` says until when, and the
tracker's `hold_until` reports it, so the loop leaves the project alone until then. The client
retries nothing itself; the next tick asks again. The pool keeps one client per connection
across ticks, so a hold outlives the port built around it.
"""

from __future__ import annotations

import asyncio
import hashlib
import ssl
import weakref
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
from pydantic import SecretStr

__all__ = [
    "JIRA_ACCESS_TOKEN",
    "JIRA_WEBHOOK_SECRET",
    "UNTRUSTED",
    "JiraClient",
    "JiraError",
    "JiraSettings",
    "forget_client",
    "http_transport",
    "pooled_client",
    "tls_verify",
]

JIRA_ACCESS_TOKEN: Final = "JIRA_ACCESS_TOKEN"
JIRA_WEBHOOK_SECRET: Final = "JIRA_WEBHOOK_SECRET"
UNTRUSTED: Final = "Jira's HTTPS certificate is not trusted"

_PREFIXES: Final = ("/rest/api/2/", "/secure/attachment/")
_TIMEOUT: Final = httpx.Timeout(15.0, connect=5.0)
_DEFAULT_HOLD: Final = 60
_LONGEST_HOLD: Final = 3600
_REASON_CHARS: Final = 300


@dataclass(frozen=True, slots=True)
class JiraSettings:
    #: The address people open Jira at, with any context path and no trailing slash.
    base_url: str
    token: SecretStr
    #: The username the token belongs to, found at connect.
    account: str
    issue_type: str = "Task"
    close_transition: str | None = None
    #: PEM of the private authorities Jira's certificate chains to; empty for a public one.
    ca_pem: str = ""


class JiraError(Exception):
    """A request Jira refused or did not answer. `status` is None when no answer came; `reason`
    is Jira's own words, at most 300 characters."""

    def __init__(self, status: int | None, reason: str) -> None:
        self.status = status
        self.reason = reason[:_REASON_CHARS]
        super().__init__(
            f"Jira answered {status}: {self.reason}" if status is not None else self.reason
        )


def http_transport() -> httpx.AsyncBaseTransport | None:
    """The transport every client uses: None, httpx's own, in production. Tests replace it."""
    return None


def tls_verify(settings: JiraSettings) -> ssl.SSLContext | bool:
    """System CAs plus the connection's pasted PEM."""
    pem = settings.ca_pem.strip()
    if not pem:
        return True
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cadata=pem)
    return ctx


class JiraClient:
    def __init__(self, settings: JiraSettings) -> None:
        self.settings = settings
        self._http: httpx.AsyncClient | None = None
        self._hold_until: datetime | None = None
        self._in_flight = 0
        self._closing = False
        self.closed = False
        #: Project key -> the id of the issue type `settings.issue_type` names there, once found.
        self.issue_type_ids: dict[str, str] = {}

    def backoff_until(self) -> datetime | None:
        """When Jira's last request to wait ends; None when none is in force."""
        held = self._hold_until
        return held if held is not None and held > datetime.now(UTC) else None

    async def get(
        self,
        path: str,
        *,
        params: Mapping[str, str | int | Sequence[str]] | None = None,
    ) -> Any:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, body: Mapping[str, Any]) -> Any:
        """Jira's answer; None on a 204."""
        return await self._request("POST", path, json=body)

    async def put(self, path: str, body: Mapping[str, Any]) -> Any:
        return await self._request("PUT", path, json=body)

    async def get_bytes(self, path: str, *, max_bytes: int) -> bytes:
        """The body of a GET, read no further than `max_bytes`: past it, `JiraError(413)`. A
        redirect is an error, since following one could carry the token elsewhere."""
        _checked(path)
        async with self._held() as http:
            try:
                async with http.stream("GET", path) as response:
                    if response.status_code >= 300:
                        await response.aread()
                        self._raise_for(response)
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise JiraError(413, f"the content is larger than {max_bytes} bytes")
                        chunks.append(chunk)
                    return b"".join(chunks)
            except httpx.HTTPError as exc:
                raise _unreached(exc) from exc

    async def aclose(self) -> None:
        """Close now, or when the last request in flight ends."""
        self._closing = True
        if not self._in_flight:
            await self._close_http()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int | Sequence[str]] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> Any:
        _checked(path)
        async with self._held() as http:
            try:
                response = await http.request(method, path, params=params, json=json)
            except httpx.HTTPError as exc:
                raise _unreached(exc) from exc
        self._raise_for(response)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise JiraError(response.status_code, "Jira's answer is not JSON") from exc

    def _raise_for(self, response: httpx.Response) -> None:
        status = response.status_code
        if status < 300:
            return
        if status < 400:
            # Not followed, since that could carry the token elsewhere; and never read as an
            # empty answer, which would read as no comments and no labels.
            raise JiraError(status, "Jira answered a redirect")
        if status == 429 or (status == 503 and "Retry-After" in response.headers):
            seconds = _retry_after(response.headers.get("Retry-After"))
            self._hold_until = datetime.now(UTC) + timedelta(seconds=seconds)
        raise JiraError(status, _jira_words(response) or f"Jira answered {status}")

    @asynccontextmanager
    async def _held(self) -> AsyncIterator[httpx.AsyncClient]:
        http = self._client()
        self._in_flight += 1
        try:
            yield http
        finally:
            self._in_flight -= 1
            if self._closing and not self._in_flight:
                await self._close_http()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            settings = self.settings
            self._http = httpx.AsyncClient(
                base_url=settings.base_url,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {settings.token.get_secret_value()}",
                },
                timeout=_TIMEOUT,
                follow_redirects=False,
                verify=tls_verify(settings),
                transport=http_transport(),
            )
            self.closed = False
        return self._http

    async def _close_http(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()
        self.closed = True


def _checked(path: str) -> None:
    """A path under one of the two prefixes that cannot climb out of it or carry a query."""
    if (
        not path.startswith(_PREFIXES)
        or any(part in {".", ".."} for part in path.split("/"))
        or "?" in path
        or "#" in path
        or "\\" in path
    ):
        raise ValueError(f"a Jira path starts {' or '.join(_PREFIXES)}, not {path[:40]!r}")


def _retry_after(value: str | None) -> int:
    try:
        seconds = int((value or "").strip())
    except ValueError:
        return _DEFAULT_HOLD
    return min(max(seconds, 0), _LONGEST_HOLD)


def _jira_words(response: httpx.Response) -> str:
    """`errorMessages` and `errors` from Jira's JSON; empty for any other body, which may be an
    HTML page that quotes the request."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    words = [str(message) for message in body.get("errorMessages") or [] if message]
    errors = body.get("errors")
    if isinstance(errors, dict):
        words += [f"{name}: {message}" for name, message in errors.items()]
    return "; ".join(words)


def _unreached(exc: httpx.HTTPError) -> JiraError:
    if isinstance(exc, httpx.TimeoutException):
        return JiraError(None, "Jira did not answer in time")
    if untrusted_certificate(exc):
        return JiraError(None, UNTRUSTED)
    return JiraError(None, f"Jira could not be reached ({type(exc).__name__})")


def untrusted_certificate(exc: BaseException) -> bool:
    """Whether `exc` was caused by a certificate that failed verification."""
    seen: set[int] = set()
    found: BaseException | None = exc
    while found is not None and id(found) not in seen:
        if isinstance(found, ssl.SSLCertVerificationError):
            return True
        seen.add(id(found))
        found = found.__cause__ or found.__context__
    return False


class _JiraPool:
    """One `JiraClient` per connection, as `gitlab.project_client` keeps one per GitLab
    connection. A changed token, address or account is a new client, and the old one closes once
    no project resolves to it."""

    def __init__(self) -> None:
        self._clients: dict[str, JiraClient] = {}
        self._fingerprints: dict[int, str] = {}

    async def client(self, project_id: int, settings: JiraSettings) -> JiraClient:
        fingerprint = _fingerprint(settings)
        if self._fingerprints.get(project_id) != fingerprint:
            await self.forget(project_id)
            self._fingerprints[project_id] = fingerprint
        client = self._clients.get(fingerprint)
        if client is None:
            client = self._clients[fingerprint] = JiraClient(settings)
        return client

    async def forget(self, project_id: int) -> None:
        old = self._fingerprints.pop(project_id, None)
        if old is not None and old not in self._fingerprints.values():
            replaced = self._clients.pop(old, None)
            if replaced is not None:
                await replaced.aclose()


def _fingerprint(settings: JiraSettings) -> str:
    parts = (
        settings.base_url,
        settings.token.get_secret_value(),
        settings.account,
        settings.issue_type,
        settings.close_transition or "",
        settings.ca_pem,
    )
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


#: Per event loop, because an `httpx.AsyncClient`'s pooled connections belong to the loop that
#: opened them.
_pools: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _JiraPool] = (
    weakref.WeakKeyDictionary()
)


def _pool() -> _JiraPool:
    loop = asyncio.get_running_loop()
    found = _pools.get(loop)
    if found is None:
        found = _pools[loop] = _JiraPool()
    return found


async def pooled_client(project_id: int, settings: JiraSettings) -> JiraClient:
    return await _pool().client(project_id, settings)


async def forget_client(project_id: int) -> None:
    """Close the project's client, as when its connection is gone."""
    await _pool().forget(project_id)
