"""The repositories a credential reaches, to pick one from: a convenience list, never authority.

A request either types a credential and its host or names a project whose stored ones to use;
never both. A stored credential goes to the host the project stores and to no other. A move of
that host removes it: a GitHub save asks for it again, and a settings write to another GitLab
server drops what was given for the old one (`gitlab.project_client.forget_moved_server`). The
deployment's own credentials are used for neither: not the GitLab token, not the shared GitHub
App, whose list is a person's own sign-in (`services.github_app`). A typed or stored copy of that
App's key lists its owner's account alone, as `GitHubClient` lets it act there alone.

The host is whatever a member of any organization typed. It is checked before the first call and
before each one after it, only its own API paths are built here (no `Link`, no redirect), and time,
calls and bytes are bounded. What comes back is data: three typed fields of each row are kept, and
no message repeats what a host sent. Nothing is stored or logged.
"""

from __future__ import annotations

import asyncio
import json
import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

import httpx
from githubkit import AppAuthStrategy, GitHub
from githubkit.auth.app import AppAuth
from githubkit.cache import MemCacheStrategy
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.registry import project_forge
from orchestrator.api.schemas.admin import (
    RepositorySearchIn,
    RepositorySearchOut,
    RepositorySearchRow,
)
from orchestrator.api.services.errors import (
    Conflict,
    Invalid,
    NotFound,
    Unavailable,
    UpstreamFailed,
    as_sentence,
)
from orchestrator.db.models import Project
from orchestrator.forge.host import GITHUB_ORIGIN, tls_verify
from orchestrator.forge.hosts import (
    HostLookupFailed,
    HostRefused,
    check_base_url,
    check_project_github,
    checked_github_host,
)
from orchestrator.github.connection import (
    GitHubConnection,
    connection_for_project,
    copied_deployment_app,
    github_bag,
)
from orchestrator.github.private_key import private_key_problem
from orchestrator.github.scopes import check_granted
from orchestrator.gitlab.client import tls_verify as gitlab_tls_verify
from orchestrator.gitlab.project_client import gitlab_bag, settings_for_project
from orchestrator.secrets.crypto import DecryptionError
from orchestrator.settings import GitLabSettings, get_settings, normalized_origin

__all__ = ["HttpFactory", "open_http", "search_repositories"]

MAX_REPOSITORIES: Final = 1000
MAX_INSTALLATIONS: Final = 50
MAX_CALLS: Final = 120
MAX_SECONDS: Final = 25.0
#: A hundred of GitHub's or GitLab's rows take about 1 MB.
MAX_BYTES: Final = 2 * 1024 * 1024
MAX_TOTAL_BYTES: Final = 32 * 1024 * 1024
PER_PAGE: Final = 100
#: GitLab's Maintainer.
_MAINTAINER: Final = 40
_METADATA: Final = {"metadata": "read"}
_HEADERS: Final = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

_GITHUB_NAME: Final = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
_GITLAB_NAME: Final = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+")
_MAX_NAME: Final = 512

type Verify = ssl.SSLContext | bool
type HttpFactory = Callable[[Verify], httpx.AsyncClient]


def open_http(verify: Verify) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=verify, follow_redirects=False, timeout=httpx.Timeout(10.0, connect=5.0)
    )


class _Refused(Exception):
    """The host answered with a status that is not the one asked for."""

    def __init__(self, status: int, *, limited: bool) -> None:
        super().__init__(status)
        self.status = status
        self.limited = limited


class _Unreadable(Exception):
    """An answer too large, or not the JSON asked for."""


class _Spent(Exception):
    """The calls or the bytes one search may use."""


@dataclass
class _Host:
    """One search's calls to one API: every one is here, so every bound is."""

    http: httpx.AsyncClient
    api: str
    #: Checked again before each call. The lookup is kept two minutes, longer than a search, so
    #: this notices a moved name only when the kept answer lapses meanwhile. None for github.com,
    #: whose API is a constant.
    checked: str | None
    operator_base: str
    calls: int = 0
    received: int = 0

    async def call(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        want: int = 200,
    ) -> Any:
        self.calls += 1
        if self.calls > MAX_CALLS:
            raise _Spent
        if self.checked is not None:
            await check_base_url(self.checked, operator_base=self.operator_base)
        try:
            request = self.http.build_request(
                method,
                f"{self.api}{path}",
                params=params,
                json=body,
                headers={**headers, "Accept-Encoding": "identity"},
            )
        except (httpx.InvalidURL, UnicodeError):  # idna's errors are UnicodeErrors
            raise HostRefused("The server URL is not one that can be called") from None
        if normalized_origin(str(request.url)) != normalized_origin(self.api):
            # httpx and urllib must agree on which host was checked.
            raise HostRefused("The server URL is not one that can be called")
        try:
            response = await self.http.send(request, stream=True, follow_redirects=False)
        except (httpx.InvalidURL, UnicodeError):
            # A redirect's target is read even when it is not followed.
            raise _Unreadable from None
        try:
            if response.status_code != want:
                limited = response.status_code == 429 or (
                    response.status_code == 403
                    and (
                        response.headers.get("x-ratelimit-remaining") == "0"
                        or "retry-after" in response.headers
                    )
                )
                raise _Refused(response.status_code, limited=limited)
            content = bytearray()
            # Raw: a small encoded body may decode to any size, and then is no JSON.
            async for chunk in response.aiter_raw():
                content += chunk
                self.received += len(chunk)
                if len(content) > MAX_BYTES:
                    raise _Unreadable
                if self.received > MAX_TOTAL_BYTES:
                    raise _Spent
        finally:
            await response.aclose()
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            raise _Unreadable from None


@dataclass
class _Found:
    name: re.Pattern[str]
    rows: dict[str, RepositorySearchRow] = field(default_factory=dict[str, RepositorySearchRow])
    truncated: bool = False

    @property
    def full(self) -> bool:
        return len(self.rows) > MAX_REPOSITORIES

    def add(self, name: object, private: bool, branch: object) -> None:
        if not isinstance(name, str) or len(name) > _MAX_NAME or not self.name.fullmatch(name):
            return
        if not {".", ".."}.isdisjoint(name.split("/")):
            return
        if not isinstance(branch, str) or not branch.isprintable() or not 0 < len(branch) <= 255:
            branch = None
        self.rows.setdefault(
            name.lower(),
            RepositorySearchRow(full_name=name, private=private, default_branch=branch),
        )

    def out(self) -> RepositorySearchOut:
        rows = sorted(self.rows.values(), key=lambda row: row.full_name.lower())
        return RepositorySearchOut(
            repositories=rows[:MAX_REPOSITORIES], truncated=self.truncated or self.full
        )


@dataclass(frozen=True)
class _Credential:
    """What one search uses, resolved before any call."""

    github: GitHubConnection | None = None
    gitlab: GitLabSettings | None = None


# --- which credential ---------------------------------------------------------------------------


def _typed(value: str | SecretStr | None) -> str:
    text = value.get_secret_value() if isinstance(value, SecretStr) else value
    return (text or "").strip()


def _header_value(token: str) -> str:
    """httpx refuses any other in words that repeat it."""
    if not token.isascii() or not token.isprintable() or " " in token:
        raise Invalid("This token holds a character that no token has.")
    return token


def _typed_origin(url: str) -> None:
    """Before any check whose message repeats the URL, which may carry a password."""
    if url and (normalized_origin(url) is None or "?" in url or "#" in url):
        raise Invalid(
            "The server URL must be an http or https URL with an ASCII host, and no user name, "
            "password, query or fragment."
        )


async def _typed_credential(change: RepositorySearchIn) -> _Credential:
    base, ca = _typed(change.base_url), _typed(change.ca_bundle)
    key, token = _typed(change.private_key), _typed(change.token)
    _typed_origin(base)
    if ca and not ca.startswith("-----BEGIN"):
        raise Invalid("Paste the CA certificate as PEM text.")
    if change.kind == "gitlab":
        return await _typed_gitlab(base, ca, token)
    bag = {"base_url": base, "ca_bundle": ca}
    check_project_github({"github": bag})
    host = await checked_github_host({"github": bag})
    app_id = _typed(change.app_id)
    if change.kind == "app":
        if not app_id or not app_id.isprintable():
            raise Invalid("Enter the GitHub App's ID.")
        if not key:
            raise Invalid("Enter the GitHub App's private key.")
    elif not token:
        raise Invalid("Enter a GitHub token.")
    return _Credential(
        github=GitHubConnection(
            mode=change.kind,
            app_id=app_id if change.kind == "app" else "",
            private_key=SecretStr(key) if change.kind == "app" else None,
            token=SecretStr(token) if change.kind == "token" else None,
            webhook_secret=None,
            bot_login="",
            installations={},
            host=host,
        ),
    )


async def _typed_gitlab(base: str, ca: str, token: str) -> _Credential:
    operator = get_settings().gitlab
    own = normalized_origin(operator.base_url) if operator.base_url.strip() else None
    base = base or operator.base_url.strip()
    if not base:
        raise Invalid("Enter the GitLab server URL.")
    await check_base_url(base)
    if not token:
        raise Invalid("Enter a GitLab token.")
    path = None
    if not ca and normalized_origin(base) == own:
        ca, path = operator.ca_pem, operator.ca_bundle
        if path is not None and str(path).strip().startswith("-----BEGIN"):
            ca, path = ca or str(path).strip(), None
    return _Credential(
        gitlab=GitLabSettings(
            base_url=base, token=SecretStr(token), ca_bundle=path, ca_pem=ca
        )
    )


def _refuse_typed_beside_stored(change: RepositorySearchIn) -> None:
    for name in ("base_url", "ca_bundle", "app_id", "private_key", "token"):
        if getattr(change, name) is not None:
            raise Invalid(f"The project's stored credentials take no {name}.")


async def _stored_credential(
    session: AsyncSession, organization_id: int, change: RepositorySearchIn
) -> _Credential:
    """Locked against a save, so a secret and the host it was stored for are read together."""
    _refuse_typed_beside_stored(change)
    project = (
        await session.execute(
            select(Project)
            .where(Project.id == change.project_id, Project.organization_id == organization_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if project is None:
        raise NotFound("Project not found.")
    if change.kind == "gitlab":
        return await _stored_gitlab(session, project)
    if github_bag(project).get("mode") != change.kind:
        raise Invalid("This project stores no such GitHub connection.")
    await checked_github_host(project.settings)
    connection = await connection_for_project(session, project)
    if connection is None or connection.mode != change.kind:
        raise Invalid("This project's GitHub connection is not complete.")
    return _Credential(github=connection)


async def _stored_gitlab(session: AsyncSession, project: Project) -> _Credential:
    if await project_forge(session, project) != "gitlab":
        raise Invalid("This project stores no GitLab connection.")
    own_base = str(gitlab_bag(project).get("base_url") or "").strip()
    if own_base:
        await check_base_url(own_base)
    settings = await settings_for_project(session, project, deployment_token=False)
    if settings is None:
        raise Invalid("This project stores no GitLab server URL and token of its own.")
    return _Credential(gitlab=settings)


# --- the lists ----------------------------------------------------------------------------------


def _rows(page: Any, key: str | None = None) -> list[dict[str, Any]]:
    found = page.get(key) if key is not None and isinstance(page, dict) else page
    if not isinstance(found, list):
        raise _Unreadable
    return [row for row in found if isinstance(row, dict)]


async def _pages(
    host: _Host,
    path: str,
    headers: dict[str, str],
    found: _Found,
    keep: Callable[[dict[str, Any]], None],
    *,
    key: str | None = None,
    params: dict[str, str] | None = None,
    enough: Callable[[], bool] = lambda: False,
) -> None:
    page = 1
    while not (found.full or enough()):
        query = {**(params or {}), "per_page": str(PER_PAGE), "page": str(page)}
        rows = _rows(await host.call("GET", path, headers, params=query), key)
        last = len(rows) < PER_PAGE
        for row in rows[:PER_PAGE]:
            if found.full:
                break
            keep(row)
        if last:
            return
        # Not beside the next page's body.
        del rows
        page += 1


async def _list_token(host: _Host, token: str, found: _Found) -> None:
    def keep(row: dict[str, Any]) -> None:
        permissions = row.get("permissions")
        if isinstance(permissions, dict) and permissions.get("push") is True:
            found.add(
                row.get("full_name"), row.get("private") is not False, row.get("default_branch")
            )

    headers = {**_HEADERS, "Authorization": f"Bearer {_header_value(token)}"}
    await _pages(host, "/user/repos", headers, found, keep, params={"sort": "full_name"})


async def _app_jwt(connection: GitHubConnection) -> str:
    key = connection.private_key
    if key is None:
        raise Invalid("Enter the GitHub App's private key.")
    pem = key.get_secret_value()
    # githubkit signs, and sends nothing. Its own cache: the default is shared by every project.
    github = GitHub(
        AppAuthStrategy(connection.app_id, pem), cache_strategy=MemCacheStrategy()
    )
    try:
        return await asyncio.to_thread(AppAuth(github, connection.app_id, pem).get_jwt)
    except Exception:  # PyJWT and cryptography raise many kinds, and may name what they read
        raise Invalid("The GitHub App's private key could not sign. Paste it again.") from None


async def _only_account(
    host: _Host, headers: dict[str, str], connection: GitHubConnection
) -> str | None:
    """The one account to list when this is the deployment's App, by GitHub's own word of which
    App signed. None for any other App."""
    deployment = copied_deployment_app(connection)
    if deployment is None:
        return None
    app = await host.call("GET", "/app", headers)
    owner = app.get("owner") if isinstance(app, dict) else None
    login = owner.get("login") if isinstance(owner, dict) else None
    if not isinstance(app, dict) or type(app.get("id")) is not int:
        raise _Unreadable
    if str(app["id"]) != deployment:
        return None
    if not isinstance(login, str) or not login:
        raise Invalid("GitHub does not name the account that owns this App.")
    return login.lower()


async def _list_app(host: _Host, connection: GitHubConnection, found: _Found) -> None:
    headers = {**_HEADERS, "Authorization": f"Bearer {await _app_jwt(connection)}"}
    only = await _only_account(host, headers, connection)
    installations: list[int] = []

    def installed(row: dict[str, Any]) -> None:
        account = row.get("account")
        login = account.get("login") if isinstance(account, dict) else None
        number = row.get("id")
        if type(number) is not int or row.get("suspended_at") is not None:
            return
        if only is None or (isinstance(login, str) and login.lower() == only):
            installations.append(number)

    await _pages(
        host,
        "/app/installations",
        headers,
        found,
        installed,
        enough=lambda: len(installations) > MAX_INSTALLATIONS,
    )
    if len(installations) > MAX_INSTALLATIONS:
        found.truncated = True
    for installation in installations[:MAX_INSTALLATIONS]:
        if found.full:
            return
        try:
            await _list_installation(host, headers, installation, found, only)
        except _Refused as exc:
            # One account's own refusal, as an installation removed or suspended meanwhile.
            if exc.limited or exc.status not in (403, 404):
                raise
            found.truncated = True


async def _list_installation(
    host: _Host, headers: dict[str, str], installation: int, found: _Found, only: str | None
) -> None:
    minted = await host.call(
        "POST",
        f"/app/installations/{installation}/access_tokens",
        headers,
        body={"permissions": dict(_METADATA)},
        want=201,
    )
    token = minted.get("token") if isinstance(minted, dict) else None
    granted = minted.get("permissions") if isinstance(minted, dict) else None
    if not isinstance(token, str) or not isinstance(granted, dict):
        raise _Unreadable
    if check_granted(_METADATA, {str(scope): str(level) for scope, level in granted.items()}):
        raise UpstreamFailed("GitHub granted another token than the one asked for.")

    def keep(row: dict[str, Any]) -> None:
        name = row.get("full_name")
        if only is None or str(name).partition("/")[0].lower() == only:
            found.add(name, row.get("private") is not False, row.get("default_branch"))

    await _pages(
        host,
        "/installation/repositories",
        {**_HEADERS, "Authorization": f"Bearer {_header_value(token)}"},
        found,
        keep,
        key="repositories",
    )


async def _list_gitlab(host: _Host, token: str, found: _Found) -> None:
    def keep(row: dict[str, Any]) -> None:
        if row.get("archived") is not True:
            found.add(
                row.get("path_with_namespace"),
                row.get("visibility") != "public",
                row.get("default_branch"),
            )

    await _pages(
        host,
        "/projects",
        {"PRIVATE-TOKEN": _header_value(token)},
        found,
        keep,
        params={
            "membership": "true",
            "min_access_level": str(_MAINTAINER),
            "archived": "false",
            "order_by": "id",
        },
    )


def _bounds(credential: _Credential) -> tuple[Verify, str, str | None, str]:
    """TLS, the API, the URL to re-check, and the origin that is the operator's own."""
    if credential.gitlab is not None:
        gitlab = credential.gitlab
        try:
            verify = gitlab_tls_verify(gitlab)
        except (OSError, TypeError, ValueError):  # ssl.SSLError is an OSError
            raise Invalid("The GitLab server's CA certificate could not be read.") from None
        return verify, gitlab.api_url, gitlab.base_url, get_settings().gitlab.base_url
    assert credential.github is not None
    host = credential.github.host
    try:
        verify = tls_verify(host)
    except (OSError, TypeError, ValueError):
        raise Invalid("The GitHub server's CA certificate could not be read.") from None
    return verify, host.api_url, None if host.web_origin == GITHUB_ORIGIN else host.web_origin, ""


async def _collect(credential: _Credential, http_for: HttpFactory, found: _Found) -> None:
    verify, api, checked, operator_base = _bounds(credential)
    async with http_for(verify) as http:
        host = _Host(http, api, checked, operator_base)
        if credential.gitlab is not None:
            await _list_gitlab(host, credential.gitlab.token.get_secret_value(), found)
        elif credential.github is not None and credential.github.token is not None:
            await _list_token(host, credential.github.token.get_secret_value(), found)
        elif credential.github is not None:
            await _list_app(host, credential.github, found)


def _check_key(credential: _Credential) -> None:
    """A stored one too: it may have been saved before a save checked it."""
    key = credential.github.private_key if credential.github is not None else None
    problem = private_key_problem(key.get_secret_value()) if key is not None else None
    if problem is not None:
        raise Invalid(problem)


async def _resolve(
    session: AsyncSession, organization_id: int, change: RepositorySearchIn
) -> _Credential:
    if change.project_id is None:
        return await _typed_credential(change)
    return await _stored_credential(session, organization_id, change)


def _refusal(forge: str, refused: _Refused) -> Exception:
    """Closed words: a host's body, headers and reason are never repeated."""
    if refused.limited:
        return Unavailable(f"{forge}'s rate limit for this credential is spent. Try again later.")
    if refused.status in (401, 403):
        return Invalid(f"{forge} refused this credential.")
    if 300 <= refused.status < 400:
        return Invalid("The server answered with a redirect. Enter the URL it redirects to.")
    if refused.status < 500:
        return Invalid(f"The server did not answer as {forge} does. Check the server URL.")
    return UpstreamFailed(f"{forge} answered {refused.status}. Try again.")


async def search_repositories(
    session: AsyncSession,
    organization_id: int,
    change: RepositorySearchIn,
    *,
    http_for: HttpFactory,
) -> RepositorySearchOut:
    forge = "GitLab" if change.kind == "gitlab" else "GitHub"
    found = _Found(_GITLAB_NAME if change.kind == "gitlab" else _GITHUB_NAME)
    try:
        credential = await _resolve(session, organization_id, change)
        _check_key(credential)
        # Nothing is written: this lets the row and the connection go while the host answers.
        await session.commit()
        async with asyncio.timeout(MAX_SECONDS):
            await _collect(credential, http_for, found)
    except HostRefused as exc:
        raise Invalid(as_sentence(str(exc))) from None
    except HostLookupFailed as exc:
        raise Unavailable(as_sentence(str(exc))) from None
    except DecryptionError:
        raise Conflict("The stored credential cannot be read. Enter it again.") from None
    except _Refused as exc:
        raise _refusal(forge, exc) from None
    except _Unreadable:
        raise UpstreamFailed(f"The server's answer is not one {forge} gives.") from None
    except (TimeoutError, _Spent):
        if not found.rows:
            raise UpstreamFailed(f"{forge} took too long to answer. Try again.") from None
        found.truncated = True
    except httpx.HTTPError:
        raise UpstreamFailed(
            f"{forge} could not be reached. Check the server URL and its CA certificate."
        ) from None
    return found.out()
