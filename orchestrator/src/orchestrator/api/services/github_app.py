"""Who may connect which repository through the deployment's GitHub App (mode `factorial`).

The App's key reaches every customer's installation, so a project's authority over a repository is
a person's: they sign in to GitHub, and GitHub says which repositories they administer. That
answer is kept ten minutes as a proof (`GitHubRepoProof`) for one person, one organization and one
dashboard session. The token is used for the reading and revoked, and is never stored, logged or
returned.

Nothing here reads an ID from the browser. The hosts are constants: no project setting moves them.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.access import Permission
from orchestrator.access.accounts import needs_verification, session_ended, user_by_email
from orchestrator.access.decision import Caller, allowed
from orchestrator.api.sessions import SignedSession
from orchestrator.db.models import GitHubRepoProof
from orchestrator.settings import GitHubAppSettings, Settings

__all__ = [
    "AUTHORIZE_URL",
    "Person",
    "Proof",
    "ProvenRepository",
    "SignInFailed",
    "SignInResult",
    "available",
    "forget_session",
    "may_manage",
    "person_of",
    "read_sign_in",
    "session_key",
    "store_proof",
    "unexpired_proof",
]

logger = logging.getLogger(__name__)

AUTHORIZE_URL: Final = "https://github.com/login/oauth/authorize"
_TOKEN_URL: Final = "https://github.com/login/oauth/access_token"
_API: Final = "https://api.github.com"
_API_HEADERS: Final = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

PROOF_LIFE: Final = "10 minutes"
PER_PAGE: Final = 100
#: One sign-in's bounds: pages read, seconds spent reading, repositories kept.
MAX_PAGES: Final = 60
MAX_SECONDS: Final = 30.0
MAX_REPOSITORIES: Final = 5000
#: The exchange and the read together, so with the revoke's own 10 seconds after them the
#: callback answers inside 50 seconds, under the load balancer's 60-second idle timeout.
MAX_TOTAL_SECONDS: Final = 38.0

_FULL_NAME: Final = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")


class SignInFailed(Exception):
    """GitHub did not complete the sign-in. The message holds nothing GitHub sent."""


@dataclass(frozen=True, slots=True)
class Person:
    """One signed-in dashboard session. `session_key` names the session itself, so a proof made
    in one browser answers no other, not even another of the same person's."""

    user_id: int
    email: str
    verified: bool
    epoch: int
    #: When the session lapses, in Unix seconds.
    expires: int
    session_key: str


@dataclass(frozen=True, slots=True)
class ProvenRepository:
    id: int
    full_name: str
    installation_id: int


@dataclass(frozen=True, slots=True)
class SignInResult:
    login: str
    repositories: tuple[ProvenRepository, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class Proof:
    login: str
    repositories: tuple[ProvenRepository, ...]
    truncated: bool
    expires_at: datetime


def available(settings: Settings) -> bool:
    """The callback is built from the external URL alone, and the flow cookie is signed with a key
    from the API token, so without either there is no sign-in."""
    return (
        settings.github_app.configured
        and bool(settings.auth.external_url.strip())
        and bool(settings.api_token.get_secret_value())
    )


def session_key(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


async def person_of(
    session: AsyncSession, signed: SignedSession, cookie: str, settings: Settings
) -> Person | None:
    """The account behind a signed session that still stands, else None."""
    if needs_verification(verified=signed.verified, mail=settings.mail.enabled):
        return None
    if await session_ended(
        session, email=signed.email, verified=signed.verified, epoch=signed.epoch
    ):
        return None
    user = await user_by_email(session, signed.email)
    if user is None:
        return None
    return Person(
        user_id=user.id,
        email=user.email,
        verified=signed.verified,
        epoch=signed.epoch,
        expires=signed.expires,
        session_key=session_key(cookie),
    )


async def may_manage(session: AsyncSession, person: Person, organization_id: int) -> bool:
    """Whether the person's session still stands and their role still holds `projects:manage`."""
    if person.expires < datetime.now(UTC).timestamp():
        return False
    if await session_ended(
        session, email=person.email, verified=person.verified, epoch=person.epoch
    ):
        return False
    return await allowed(
        session, Caller(person.email), organization_id, Permission.PROJECTS_MANAGE
    )


# --- the sign-in, at GitHub -----------------------------------------------------------------


def _object(response: httpx.Response) -> dict[str, Any]:
    if response.status_code != 200:
        raise SignInFailed(f"GitHub answered {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise SignInFailed("GitHub's answer is not JSON") from None
    if not isinstance(body, dict):
        raise SignInFailed("GitHub's answer is not an object")
    return body


async def _exchange(
    http: httpx.AsyncClient,
    app: GitHubAppSettings,
    *,
    code: str,
    redirect_uri: str,
    verifier: str,
) -> str:
    body = _object(
        await http.post(
            _TOKEN_URL,
            data={
                "client_id": app.client_id,
                "client_secret": app.client_secret.get_secret_value(),
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
    )
    # GitHub refuses a code with a 200 that says `error`.
    token = body.get("access_token")
    if "error" in body or not isinstance(token, str) or not token:
        raise SignInFailed("GitHub refused the code")
    return token


async def _revoke(http: httpx.AsyncClient, app: GitHubAppSettings, token: str) -> None:
    try:
        response = await http.request(
            "DELETE",
            f"{_API}/applications/{app.client_id}/token",
            json={"access_token": token},
            auth=(app.client_id, app.client_secret.get_secret_value()),
            headers=_API_HEADERS,
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        logger.warning("a GitHub sign-in's token was not revoked: %s", type(exc).__name__)
        return
    if response.status_code != 204:
        logger.warning("a GitHub sign-in's token was not revoked: %s", response.status_code)


class _Reader:
    """Reads GitHub as the person, within one sign-in's bounds. `truncated` once it left some of
    what GitHub listed unread."""

    def __init__(self, http: httpx.AsyncClient, token: str) -> None:
        self._http = http
        self._headers = {**_API_HEADERS, "Authorization": f"Bearer {token}"}
        self._pages = 0
        self._until = time.monotonic() + MAX_SECONDS
        self.truncated = False

    async def get(self, path: str, **params: int) -> httpx.Response:
        return await self._http.get(
            f"{_API}{path}", params=params, headers=self._headers, follow_redirects=False
        )

    async def listing(
        self, path: str, key: str, *, skippable: bool = False
    ) -> list[Mapping[str, Any]]:
        """Every page of `path`, until GitHub's own count is read, or a page is empty. A
        `skippable` one that GitHub refuses, as under one account's own SSO rule, leaves the
        person's other accounts standing."""
        rows: list[Mapping[str, Any]] = []
        page, read = 1, 0
        while True:
            if self._pages >= MAX_PAGES or time.monotonic() >= self._until:
                self.truncated = True
                return rows
            self._pages += 1
            response = await self.get(path, per_page=PER_PAGE, page=page)
            if skippable and response.status_code in (403, 404):
                self.truncated = True
                return rows
            body = _object(response)
            found = body.get(key)
            if not isinstance(found, list):
                raise SignInFailed(f"GitHub's answer lists no {key}")
            rows.extend(row for row in found if isinstance(row, dict))
            read += len(found)
            total = body.get("total_count")
            if not found or (isinstance(total, int) and read >= total):
                return rows
            page += 1


def _id(value: object) -> int | None:
    # bool is an int to isinstance.
    return value if type(value) is int and value > 0 else None


def _installation(row: Mapping[str, Any], app: GitHubAppSettings) -> tuple[int, str] | None:
    """A live installation of this App and the account it is on, else None."""
    found, account = _id(row.get("id")), row.get("account")
    login = account.get("login") if isinstance(account, dict) else None
    if found is None or not isinstance(login, str) or not login:
        return None
    if str(row.get("app_id")) != app.app_id or row.get("suspended_at") is not None:
        return None
    return found, login.lower()


def _administered(
    row: Mapping[str, Any], installation: int, owner: str
) -> ProvenRepository | None:
    """The repository, if the person administers it and the installation's account owns it."""
    found, name, permissions = _id(row.get("id")), row.get("full_name"), row.get("permissions")
    if found is None or not isinstance(name, str) or not _FULL_NAME.fullmatch(name):
        return None
    if not isinstance(permissions, dict) or permissions.get("admin") is not True:
        return None
    if name.lower().partition("/")[0] != owner:
        return None
    return ProvenRepository(found, name, installation)


async def _read(reader: _Reader, app: GitHubAppSettings) -> SignInResult:
    login = _object(await reader.get("/user")).get("login")
    if not isinstance(login, str) or not login:
        raise SignInFailed("GitHub did not say who signed in")
    repositories: dict[int, ProvenRepository] = {}
    for row in await reader.listing("/user/installations", "installations"):
        installation = _installation(row, app)
        if installation is None:
            continue
        found, owner = installation
        held = await reader.listing(
            f"/user/installations/{found}/repositories", "repositories", skippable=True
        )
        for repo in held:
            entry = _administered(repo, found, owner)
            if entry is None:
                continue
            if len(repositories) >= MAX_REPOSITORIES:
                reader.truncated = True
                break
            repositories[entry.id] = entry
    ordered = tuple(sorted(repositories.values(), key=lambda entry: entry.full_name.lower()))
    return SignInResult(login, ordered, reader.truncated)


async def read_sign_in(
    http: httpx.AsyncClient,
    app: GitHubAppSettings,
    *,
    code: str,
    redirect_uri: str,
    verifier: str,
) -> SignInResult:
    """What GitHub says the person who holds `code` administers, or `SignInFailed`."""
    token: str | None = None
    try:
        try:
            async with asyncio.timeout(MAX_TOTAL_SECONDS):
                token = await _exchange(
                    http, app, code=code, redirect_uri=redirect_uri, verifier=verifier
                )
                return await _read(_Reader(http, token), app)
        finally:
            if token is not None:
                await _revoke(http, app, token)
    except TimeoutError:
        raise SignInFailed("GitHub took too long to answer") from None
    except httpx.HTTPError as exc:
        raise SignInFailed(f"GitHub could not be reached: {type(exc).__name__}") from None


# --- the proof, in the database -------------------------------------------------------------


async def store_proof(
    session: AsyncSession, person: Person, organization_id: int, result: SignInResult
) -> None:
    """Replaces the person's earlier proof for the organization, and deletes the expired ones."""
    values: dict[str, Any] = {
        "session_key": person.session_key,
        "github_login": result.login,
        "repositories": [asdict(entry) for entry in result.repositories],
        "truncated": result.truncated,
        "expires_at": func.clock_timestamp() + text(f"interval '{PROOF_LIFE}'"),
    }
    await session.execute(
        insert(GitHubRepoProof)
        .values(user_id=person.user_id, organization_id=organization_id, **values)
        .on_conflict_do_update(
            index_elements=[GitHubRepoProof.user_id, GitHubRepoProof.organization_id],
            set_={**values, "created_at": func.now()},
        )
    )
    # Last, and skipping what another sign-in holds: the write above may wait for one, and waits
    # holding no row but its own, so two never wait on each other.
    expired = (
        select(GitHubRepoProof.id)
        .where(GitHubRepoProof.expires_at <= func.clock_timestamp())
        .with_for_update(skip_locked=True)
    )
    await session.execute(
        delete(GitHubRepoProof)
        .where(GitHubRepoProof.id.in_(expired))
        .execution_options(synchronize_session=False)
    )


async def forget_session(session: AsyncSession, cookie: str) -> None:
    """Delete the proofs this one cookie's session has made so far: a copy of the cookie outlives
    a sign-out. A proof from the person's other sessions, or one a callback still reading GitHub
    writes later, stays until its minutes end."""
    await session.execute(
        delete(GitHubRepoProof)
        .where(GitHubRepoProof.session_key == session_key(cookie))
        .execution_options(synchronize_session=False)
    )


async def unexpired_proof(
    session: AsyncSession, person: Person, organization_id: int
) -> Proof | None:
    """The person's own proof for the organization, made in this very session. Columns, not the
    row: one this session loaded earlier would answer as it was then. `clock_timestamp()`, not
    `now()`, which stands still while a save asks GitHub."""
    found = (
        await session.execute(
            select(
                GitHubRepoProof.github_login,
                GitHubRepoProof.repositories,
                GitHubRepoProof.truncated,
                GitHubRepoProof.expires_at,
            )
            .where(
                GitHubRepoProof.user_id == person.user_id,
                GitHubRepoProof.organization_id == organization_id,
                GitHubRepoProof.session_key == person.session_key,
                GitHubRepoProof.expires_at > func.clock_timestamp(),
            )
        )
    ).first()
    if found is None:
        return None
    return Proof(
        login=found.github_login,
        repositories=tuple(ProvenRepository(**entry) for entry in found.repositories),
        truncated=found.truncated,
        expires_at=found.expires_at,
    )
