"""githubkit wrapper: one client per GitHub connection (`connection.py`), and per-run tokens.

A connection is a project's own credential: an App (id + private key, one installation per
owner) or a stored token. Two credentials come out of an App connection and they are not the
same thing:

* the orchestrator's installation token, one per installation, cached and reused across ticks —
  it backs every observation (`observer.py`) and every projection (`projector.py`). The
  installation is the repo owner's: the connection's saved `installations`, else one looked up
  with the App JWT and remembered on the instance;
* an agent run's repo-scoped token, minted fresh per run with that agent's own permission request
  and never cached (design.md §7.1 items 3 and 5). GitHub caps installation tokens at one hour,
  and the worker renews a live session's token before then (rollover, decision 56), so a run
  must never inherit a token that is already half spent. The client holds each run's current
  token and revokes it when the run ends or a renewal replaces it (decision 106).

Mode `factorial` mints both with the deployment's own App key, which reaches every installation
of that App. So each mint names the repository IDs the project proved, the reply must name
exactly those repositories, an installation is never looked up, and any other repository is
refused before GitHub is called.

A token connection has neither: every call, and every run, uses the stored token, which never
expires on GitHub's clock (`RunToken.expires_at` is None).

This module is the one owner of the agent-token mint (decision S7). A runtime adapter never
mints the credential the agent runs with: that arrives through `RunSpec.secrets["GH_TOKEN"]`,
minted here from the ceiling-checked `AgentManifest.permissions`. `pool.py` keeps one client per
connection, so a rotated key or token gets a new client on its next use.

githubkit does JWT → installation token natively (tech-stack decision 6); it needs the `auth-app`
extra (PyJWT) at runtime.
"""

from __future__ import annotations

import logging
import os
import re
import ssl
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast
from urllib.parse import urlsplit

import httpx
from githubkit import AppAuthStrategy, GitHub, TokenAuthStrategy
from githubkit.cache import MemCacheStrategy
from githubkit.exception import GitHubException, RateLimitExceeded, RequestError, RequestFailed
from githubkit.retry import RetryOption, RetryServerError
from githubkit_schemas.latest.types import AppPermissionsType
from pydantic import SecretStr

from orchestrator.backoff import ConnectionBackoff
from orchestrator.forge.host import GITHUB_ORIGIN, github_host, tls_verify
from orchestrator.github.connection import GitHubConnection, copied_deployment_app
from orchestrator.github.errors import (
    AppCredentialError,
    AppNotInstalled,
    ConnectionRefused,
    NotTheAppOwners,
    RepositoryNotProven,
    TokenScopeNotGranted,
    refusal_reason,
    split_repo,
)
from orchestrator.github.scopes import (
    APP_PERMISSIONS,
    MAX_TOKEN_REPOS,
    READ_PERMISSIONS,
    check_granted,
    check_repositories,
    format_scopes,
    granted_permissions,
    parse_expiry,
)

#: github.com's API. A project on GitHub Enterprise Server reads its own from `connection.host`.
GITHUB_API_URL: Final = "https://api.github.com"

#: The per-run token's environment name: minted by the orchestrator, never stored, so never
#: expected in a secret store.
GH_TOKEN_KEY: Final = "GH_TOKEN"

__all__ = [
    "GH_TOKEN_KEY",
    "GITHUB_API_URL",
    "ConnectionBackoff",
    "GitHubClient",
    "InstallationAccess",
    "RateLimited",
    "ReadToken",
    "RunToken",
    "is_rate_limited",
]

logger = logging.getLogger(__name__)


#: Refresh this long before GitHub's one-hour expiry. Covers clock skew plus a slow tick.
TOKEN_SAFETY_MARGIN: Final = timedelta(minutes=5)

#: The module path every PyJWT exception lives under. Matched by module rather than by importing
#: `jwt`: PyJWT arrives as githubkit's `auth-app` extra, not as a dependency this layer declares,
#: and tech-stack.md forbids adopting one that is not named there. A cause that is not PyJWT's is
#: left alone rather than guessed at.
_PYJWT_MODULE_ROOT: Final = "jwt."


#: The routes whose 401 means the key is wrong: the mint, and the installation lookup that can
#: precede it. Checked rather than assumed: a status-only rule would misread a 401 the moment
#: another App-authenticated call was added inside the context manager. A GitHub Enterprise
#: Server serves the same routes under `/api/v3`.
_APP_JWT_ROUTES: Final = re.compile(
    r"^(?:/api/v3)?(?:/app/installations/\d+/access_tokens|/repos/[^/]+/[^/]+/installation)/?$"
)

_SHARED_APP_ROUTES: Final = re.compile(rf"{_APP_JWT_ROUTES.pattern}|^/app/installations/\d+/?$")

#: Statuses on those routes that a retry cannot change. 401: the JWT signed but GitHub will not
#: accept it — the key belongs to another App, or the App ID is wrong. 404: there is no such
#: installation (the lookup's own 404 is named in `installation_for`). 403 and every 5xx are
#: excluded (see `AppCredentialError`).
_APP_CREDENTIAL_STATUSES: Final = {
    401: "GitHub refused the App JWT (401). The private key does not belong to the App ID of "
    "the project's GitHub connection, or that ID is wrong",
    404: "GitHub has no such installation (404). Save the project's GitHub connection again on "
    "Git source, so Factorial reads the App's installations",
}

_SHARED_APP_STATUSES: Final = {
    401: "GitHub refused the deployment's GitHub App key (401). Its operator must replace it",
    404: "The Factorial GitHub App is no longer installed on this repository's owner",
    422: "GitHub refused the Factorial GitHub App's token request",
}


@contextmanager
def _app_credential_faults_named(*, shared: bool = False) -> Iterator[None]:
    """Turn a deterministic App-credential fault into `AppCredentialError`.

    Wraps only the two `/app/...` calls that sign with the private key; everything else keeps the
    class githubkit raised and its retry posture.

    `RequestFailed` is handled FIRST because it is a `RequestError` subclass: ordered the other
    way, a rejected-JWT 401 would fall into the cause-based arm, find `__cause__` None, and be
    re-raised as retryable.

    `shared` is the deployment's own App, whose key no project can paste again. Its mint names
    repository IDs, so a 422 is either one the installation does not hold, which a person chooses
    again, or a permission it does not grant, which says nothing of the proof.
    """
    try:
        yield
    except RequestFailed as exc:
        if (
            shared
            and exc.response.status_code == 403
            and _APP_JWT_ROUTES.search(urlsplit(str(exc.request.url)).path)
            # A 403 is also a rate limit: only GitHub's own words tell a suspension apart.
            and "suspended" in (why := refusal_reason(exc)).lower()
        ):
            raise RepositoryNotProven(
                f"The Factorial GitHub App is suspended on this repository's owner ({why}). An "
                "owner of the account must unsuspend it on GitHub"
            ) from exc
        statuses = _SHARED_APP_STATUSES if shared else _APP_CREDENTIAL_STATUSES
        detail = statuses.get(exc.response.status_code)
        routes = _SHARED_APP_ROUTES if shared else _APP_JWT_ROUTES
        if detail is None or not routes.search(urlsplit(str(exc.request.url)).path):
            raise
        if shared and exc.response.status_code != 401:
            why = refusal_reason(exc)
            if exc.response.status_code == 422 and "permission" in why.lower():
                raise ConnectionRefused(
                    f"{detail} ({why}). The App must hold the permission, and an owner of the "
                    "account must accept it on GitHub"
                ) from exc
            if exc.response.status_code == 404 or "repositor" in why.lower():
                raise RepositoryNotProven(f"{detail} ({why})") from exc
            raise ConnectionRefused(f"{detail} ({why})") from exc
        raise (ConnectionRefused if shared else AppCredentialError)(
            f"{detail}. Retrying won't help, because GitHub refuses the same key and installation "
            "again"
        ) from exc
    except RequestError as exc:
        module = "" if exc.__cause__ is None else type(exc.__cause__).__module__
        if module != "jwt" and not module.startswith(_PYJWT_MODULE_ROOT):
            raise
        cause = exc.__cause__
        if shared:
            raise ConnectionRefused(
                "the deployment's GitHub App private key could not sign the App JWT "
                f"({type(cause).__name__}). Its operator must replace it. Retrying won't help"
            ) from exc
        raise AppCredentialError(
            "the GitHub App private key is present but unusable: it could not sign the App JWT "
            f"({type(cause).__name__}: {cause}). Paste the App's private key again in the "
            "project's GitHub connection on Git source. Retrying won't help, because the same "
            "key fails the same way"
        ) from exc


@dataclass(frozen=True, slots=True)
class RunToken:
    """A repo-scoped installation token for one agent run, or a token connection's stored token
    (`expires_at` None). `SecretStr` so it cannot be logged by accident. The worker reads none of
    `expires_at`; rollover runs from `minted_at`."""

    token: SecretStr
    expires_at: datetime | None
    repo: str


@dataclass(frozen=True, slots=True)
class ReadToken:
    """A read-only token over one project's repositories under one owner, for the assistant's
    process, which holds no App key (design.md §7.18)."""

    token: SecretStr
    expires_at: datetime
    repos: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InstallationAccess:
    """What the App's installation is, and whether one repo is inside it.

    The precondition under every other repo-side probe. When a repo sits outside the
    installation, `repo_labels`, `repo_branch_protection` and the manifest reads all fail the
    same anonymous way, and the configuration page can only say "not checked" five times. Read
    once, this says which of the two it is: the App is not installed at all, or it is installed
    and this repository is not among the ones it was given.

    `permissions` is the *granted* map, straight from GitHub — not what `APP_PERMISSIONS`
    requests. It is the only honest answer to "did my permission change actually take effect",
    because GitHub queues an added permission as a request the installer must accept, and until
    they do the App keeps running on the old set with no error anywhere.
    """

    account: str
    account_is_org: bool
    installation_id: str
    #: `"all"` or `"selected"` — GitHub's `repository_selection`.
    selection: str
    permissions: Mapping[str, str]
    repo_reachable: bool
    web_origin: str = GITHUB_ORIGIN

    @property
    def settings_url(self) -> str:
        """The page where repository selection and pending permission requests are handled.

        Org and user installations live at different URLs and only the org form exposes
        "selected repositories" to an owner, so this follows the account type rather than
        assuming. Reachable by the account's owners only — which is why it is a link the page
        offers, not a step it claims anyone can take.
        """
        if self.account_is_org:
            return (
                f"{self.web_origin}/organizations/{self.account}"
                f"/settings/installations/{self.installation_id}"
            )
        return f"{self.web_origin}/settings/installations/{self.installation_id}"


#: githubkit's default waits on a stalled connection for ever.
GITHUB_TIMEOUT: Final = httpx.Timeout(30.0, connect=10.0)
#: The longest one call sleeps before it retries. githubkit's default sleeps until a rate limit
#: resets, up to an hour, inside a pass that every tenant shares.
MAX_RETRY_SLEEP: Final = timedelta(seconds=5)
#: 1 s then 4 s.
_RETRY_SERVER_ERROR: Final = RetryServerError(max_retry=2)


_APP_LIMIT: Final = ("app",)
_TOKEN_LIMIT: Final = ("token",)
#: A revoke runs inside a tick's transaction, so a slow GitHub gets this long, once.
REVOKE_TIMEOUT: Final = httpx.Timeout(5.0)


class RateLimited(ConnectionBackoff):
    """This connection spent its GitHub rate limit, and nothing calls GitHub on it until `until`."""

    def __init__(self, until: datetime) -> None:
        super().__init__(f"GitHub rate limit reached; calls resume at {until.isoformat()}")
        self.until = until


def is_rate_limited(exc: BaseException) -> bool:
    return isinstance(exc, ConnectionBackoff | RateLimitExceeded)


class _PooledTransport(httpx.AsyncHTTPTransport):
    # githubkit opens and closes an httpx client per request outside `async with`, and closing a
    # client closes its transport; this one outlives them so its pool's connections are reused.
    async def aclose(self) -> None:
        return None


_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def _pooled_transport(verify: ssl.SSLContext | bool) -> _PooledTransport | None:
    """The shared transport, unless the environment configures a proxy: a client handed a
    transport skips httpx's own proxy rules, and only httpx applies them exactly."""
    if any(os.environ.get(name) or os.environ.get(name.upper()) for name in _PROXY_VARS):
        return None
    return _PooledTransport(verify=verify)


class GitHubClient:
    """Owns one connection's credentials and hands out authenticated githubkit clients.

    One instance per connection is the intended shape (`pool.py`) — the token caches are per
    instance. `connection` None holds no credential, as the assistant's read client
    (`assistant/github_token.py`): every call that needs one refuses.
    """

    def __init__(self, connection: GitHubConnection | None) -> None:
        self.connection = connection
        host = connection.host if connection is not None else github_host(None)
        self._api_url = host.api_url
        self._web_origin = host.web_origin
        self._verify = tls_verify(host)
        saved = connection.installations if connection else {}
        self._installations = {owner.lower(): n for owner, n in saved.items()}
        #: The ones GitHub answered to this client, never a stored one.
        self._looked_up: dict[str, int] = {}
        self._tokens: dict[int, tuple[str, datetime]] = {}
        #: Owner → (token, client): rebuilt when that owner's token changes.
        self._apis: dict[str, tuple[str, GitHub[TokenAuthStrategy]]] = {}
        self._transport = _pooled_transport(self._verify)
        #: Never githubkit's default, which is one per process and keys an App's signed JWT by App
        #: ID alone: a project naming another's App ID with any key would act as that App.
        self._githubkit_cache = MemCacheStrategy()
        #: This App's ID and its owner's login, from GitHub: `app_identity`.
        self._identity: tuple[str, str | None] | None = None
        #: Process memory, per credential (`_backoff_key`): GitHub limits each installation, the
        #: App's own JWT and each stored token apart, so one spent limit never holds another.
        self._backoff: dict[Hashable, datetime] = {}
        #: Run id → (repo, the run's current minted token), revoked when the run ends or the token
        #: is replaced. Process memory: a restart forgets them, and they die within the hour.
        self._run_tokens: dict[int, tuple[str, SecretStr]] = {}

    @property
    def api_url(self) -> str:
        return self._api_url

    @property
    def web_origin(self) -> str:
        return self._web_origin

    @property
    def verify(self) -> ssl.SSLContext | bool:
        return self._verify

    # --- rate limits --------------------------------------------------------------------------

    def _backoff_key(self, repo: str) -> Hashable:
        """The limit a call on `repo` spends: the stored token's, or its owner's installation's."""
        if self.connection is not None and self.connection.mode == "token":
            return _TOKEN_LIMIT
        return ("owner", split_repo(repo)[0].lower())

    def backoff_until(self, repo: str) -> datetime | None:
        """When calls on `repo` resume, while its credential waits out a rate limit."""
        return self._waiting(self._backoff_key(repo))

    def _waiting(self, key: Hashable) -> datetime | None:
        until = self._backoff.get(key)
        return until if until is not None and until > datetime.now(UTC) else None

    def _check_backoff(self, key: Hashable) -> None:
        until = self._waiting(key)
        if until is not None:
            raise RateLimited(until)

    def _retry(self, key: Hashable) -> Callable[[GitHubException, int], RetryOption]:
        """githubkit's retry decision, bounded to `MAX_RETRY_SLEEP`. A longer rate limit is
        remembered under `key` instead, and every call on that credential refuses until it
        ends."""

        def decide(exc: GitHubException, retry_count: int) -> RetryOption:
            if isinstance(exc, RateLimitExceeded):
                if retry_count < 1 and exc.retry_after <= MAX_RETRY_SLEEP:
                    return RetryOption(True, exc.retry_after)
                until = datetime.now(UTC) + exc.retry_after
                current = self._backoff.get(key)
                if current is None or until > current:
                    self._backoff[key] = until
                logger.warning("GitHub rate limit reached on %s; it waits until %s", key, until)
                return RetryOption(False)
            return _RETRY_SERVER_ERROR(exc, retry_count)

        return decide

    def _github(
        self, auth: Any, *, backoff: Hashable, base_url: str | None = None, **extra: Any
    ) -> GitHub[Any]:
        return GitHub(
            auth,
            base_url=base_url or self._api_url,
            async_transport=self._transport,
            ssl_verify=self._verify,
            timeout=GITHUB_TIMEOUT,
            auto_retry=self._retry(backoff),
            cache_strategy=self._githubkit_cache,
            **extra,
        )

    # --- auth ---------------------------------------------------------------------------------

    def _require_connection(self) -> GitHubConnection:
        if self.connection is None:
            raise RuntimeError("this project has no GitHub connection: connect it on Git source")
        return self.connection

    def _require_app(self) -> tuple[GitHubConnection, SecretStr]:
        connection = self._require_connection()
        if connection.mode == "token" or connection.private_key is None:
            raise RuntimeError("this GitHub connection is a token, not an App")
        return connection, connection.private_key

    def _stored_token(self) -> str | None:
        connection = self._require_connection()
        if connection.mode != "token":
            return None
        if connection.token is None:
            raise RuntimeError("this GitHub token connection holds no token")
        return connection.token.get_secret_value()

    def _app_api(self) -> GitHub[AppAuthStrategy]:
        """Authenticated as the App itself (JWT). Only `/app/...` routes and the per-repo
        installation lookup accept this."""
        connection, key = self._require_app()
        self._check_backoff(_APP_LIMIT)
        return self._github(
            AppAuthStrategy(app_id=connection.app_id, private_key=key.get_secret_value()),
            backoff=_APP_LIMIT,
        )

    @property
    def _shared(self) -> bool:
        return self.connection is not None and self.connection.mode == "factorial"

    def _proven(self, repos: Sequence[str]) -> dict[str, int]:
        """`repos` with the repository IDs the project proved, or `RepositoryNotProven`."""
        stored = self._require_connection().repositories
        proven: dict[str, int] = {}
        for repo in repos:
            found = stored.get(repo.lower())
            if found is None:
                raise RepositoryNotProven(f"{repo} is not a repository this project chose")
            proven[repo.lower()] = found
        return proven

    def _proven_on(self, installation: int) -> dict[str, int]:
        """Every repository the project proved on one installation. Never empty: GitHub reads an
        empty list as every repository the installation holds."""
        found = {
            repo: n
            for repo, n in self._require_connection().repositories.items()
            if self._installations.get(split_repo(repo)[0].lower()) == installation
        }
        if not found:
            raise RepositoryNotProven("This project chose no repository on this installation")
        return found

    async def app_identity(self) -> tuple[str, str | None]:
        """The App's ID and the login of the account that owns it, as the App itself reads them;
        read once. No login for an App an enterprise owns. A key GitHub refuses is
        `AppCredentialError`; any other failed read is raised as it came, for the caller to try
        again, a dropped connection after one more try here."""
        if self._identity is not None:
            return self._identity
        with _app_credential_faults_named(shared=self._shared):
            try:
                try:
                    found = await self._authenticated_app()
                except RequestFailed:
                    raise
                except RequestError as exc:
                    if not isinstance(exc.__cause__, httpx.HTTPError):
                        raise
                    found = await self._authenticated_app()
            except RequestFailed as exc:
                # The mint would have said so, and is now never reached.
                if exc.response.status_code not in (401, 404):
                    raise
                raise (ConnectionRefused if self._shared else AppCredentialError)(
                    f"GitHub refused the App's own key ({exc.response.status_code}). The private "
                    "key does not belong to the App ID of the project's GitHub connection, or "
                    "that ID is wrong"
                ) from exc
        owner = found.get("owner") or {}
        app_id, login = found.get("id"), owner.get("login")
        if type(app_id) is not int:
            raise AppCredentialError("GitHub answered GET /app with no ID")
        self._identity = (str(app_id), login.lower() if isinstance(login, str) else None)
        return self._identity

    async def _authenticated_app(self) -> Any:
        async with self._app_api() as app:
            return (await app.rest.apps.async_get_authenticated()).json() or {}

    async def _app_owner_for(self, repo: str) -> str | None:
        """None for every connection but a project's own copy of the deployment's App; for that
        one the App's owner, or `NotTheAppOwners` when `repo` is another account's."""
        connection = self._require_connection()
        deployment = copied_deployment_app(connection)
        if deployment is None:
            return None
        app_id, owner = await self.app_identity()
        if app_id != deployment:
            return None
        if not owner:
            raise AppCredentialError("GitHub does not name the account that owns this App")
        if split_repo(repo)[0].lower() != owner:
            raise NotTheAppOwners(repo, owner)
        return owner

    async def installation_for(self, repo: str) -> int:
        """The App's installation on `repo`'s owner. The deployment's App is never looked up: an
        installation made after the proof is another person's to grant."""
        connection, _key = self._require_app()
        if self._shared:
            self._proven([repo])
        only_owner = await self._app_owner_for(repo)
        owner, name = split_repo(repo)
        # One saved earlier through a moved repository's redirect could be a customer's.
        known = (self._installations if only_owner is None else self._looked_up).get(owner.lower())
        if known is not None:
            return known
        if self._shared:
            raise RepositoryNotProven(f"This project holds no installation on {owner}")
        with _app_credential_faults_named():
            async with self._app_api() as app:
                try:
                    resp = await app.rest.apps.async_get_repo_installation(owner, name)
                except RequestFailed as exc:
                    if exc.response.status_code != 404:
                        raise
                    raise AppNotInstalled(connection.app_id, owner) from exc
        if only_owner is not None:
            # GitHub redirects a moved repository's old name, so the answer may be another's.
            answer: Any = resp.json()
            account = (answer.get("account") or {}).get("login")
            if str(account or "").lower() != only_owner:
                raise NotTheAppOwners(repo, only_owner)
        found = resp.parsed_data.id
        self._looked_up[owner.lower()] = self._installations[owner.lower()] = found
        return found

    async def _installation_token(self, installation: int) -> str:
        """The orchestrator's own token on one installation, cached until `TOKEN_SAFETY_MARGIN`
        before expiry."""
        cached = self._tokens.get(installation)
        if cached is not None and datetime.now(UTC) < cached[1] - TOKEN_SAFETY_MARGIN:
            return cached[0]
        proven = self._proven_on(installation) if self._shared else {}
        scope: dict[str, Any] = {"repository_ids": sorted(proven.values())} if proven else {}
        with _app_credential_faults_named(shared=self._shared):
            async with self._app_api() as app:
                resp = await app.rest.apps.async_create_installation_access_token(
                    installation,
                    permissions=APP_PERMISSIONS,
                    **scope,
                )
        minted = resp.parsed_data
        if self._shared:
            check_repositories(proven, minted.repositories)
        self._tokens[installation] = (minted.token, parse_expiry(minted.expires_at))
        return minted.token

    async def _token_for(self, repo: str) -> str:
        stored = self._stored_token()
        if stored is not None:
            return stored
        return await self._installation_token(await self.installation_for(repo))

    async def api(self, repo: str) -> GitHub[TokenAuthStrategy]:
        """A githubkit client that can act on `repo`: as its owner's installation, or as the
        stored token. Callers must not close it — its lifetime is the client's, not the
        caller's."""
        limit = self._backoff_key(repo)
        self._check_backoff(limit)
        token = await self._token_for(repo)
        owner = split_repo(repo)[0].lower()
        cached = self._apis.get(owner)
        if cached is None or cached[0] != token:
            cached = (token, self._github(token, backoff=limit))
            self._apis[owner] = cached
        return cached[1]

    async def describe_app(self) -> str:
        """The App's bot login, `{slug}[bot]`."""
        with _app_credential_faults_named(shared=self._shared):
            async with self._app_api() as app:
                data = (await app.rest.apps.async_get_authenticated()).parsed_data
        slug = getattr(data, "slug", None)
        if not slug:
            raise RuntimeError("GitHub answered GET /app with no App slug")
        return f"{slug}[bot]"

    async def describe_token_owner(self) -> str:
        """The login the stored token acts as."""
        token = self._stored_token()
        if token is None:
            raise RuntimeError("this GitHub connection is an App, not a token")
        async with self._github(token, backoff=_TOKEN_LIMIT) as api:
            return (await api.rest.users.async_get_authenticated()).parsed_data.login

    async def installation_access(self, repo: str) -> InstallationAccess:
        """Read the installation, then test whether `repo` is inside it.

        Two calls with two identities: the installation itself is App-JWT state (`GET
        /app/installations/{id}`), while reachability has to be asked as the installation, since
        that is the credential every other probe uses. Asking as the App would answer a question
        nobody has.

        A 403 or 404 on the repo read is the answer, not an error — that is precisely what an
        unselected repository looks like. Anything else propagates so the caller degrades to
        "not checked" rather than reporting a reachable repo as missing.
        """
        owner, name = split_repo(repo)
        installation = await self.installation_for(repo)
        with _app_credential_faults_named(shared=self._shared):
            async with self._app_api() as app:
                data = (await app.rest.apps.async_get_installation(installation)).parsed_data

        account = getattr(data, "account", None)
        granted = getattr(data, "permissions", None)
        api = await self.api(repo)
        try:
            await api.rest.repos.async_get(owner, name)
            reachable = True
        except RequestFailed as exc:
            if exc.response.status_code not in (403, 404):
                raise
            reachable = False

        return InstallationAccess(
            account=str(getattr(account, "login", "") or ""),
            account_is_org=getattr(account, "type", "") == "Organization",
            installation_id=str(installation),
            selection=str(getattr(data, "repository_selection", "") or ""),
            permissions={
                scope: level
                for scope, level in (
                    granted.model_dump(exclude_none=True) if granted is not None else {}
                ).items()
                if isinstance(level, str)
            },
            repo_reachable=reachable,
            web_origin=self._web_origin,
        )

    async def mint_run_token(self, repo: str, permissions: Mapping[str, str]) -> RunToken:
        """A token scoped to one repository and one agent's permissions (§7.1 items 3 and 5).

        `permissions` is the scope → `read`|`write` map this run asks for — the manifest's own
        `permissions:` block once `factorial.permission_policy` has checked it against the project's
        ceiling, or `APP_PERMISSIONS` when the manifest declares none. Never cached (module
        docstring). A manifest's `secrets:` block does not narrow this; scoping at mint time is
        the actual boundary (design.md §7.4).

        Raises `TokenScopeNotGranted` when GitHub's reply does not match the request in either
        direction (`check_granted`) — the orchestrator trusts token facts, never config intent
        (design.md §2.4).

        A token connection mints nothing: the run gets the stored token, scoped by whatever
        GitHub gave it when it was made.
        """
        stored = self._stored_token()
        if stored is not None:
            return RunToken(token=SecretStr(stored), expires_at=None, repo=repo)
        if self._shared and repo.lower() != self._require_connection().code_repository:
            # A process names its own `workspace.repo`, and can name the intake repository.
            raise RepositoryNotProven(f"{repo} is not this project's code repository")
        token, expires_at = await self._mint_scoped([repo], permissions)
        return RunToken(token=token, expires_at=expires_at, repo=repo)

    async def hold_run_token(self, repo: str, run_id: int, token: SecretStr) -> None:
        """Record `token` as the run's current one, revoking the one it replaces."""
        replaced = self._run_tokens.get(run_id)
        self._run_tokens[run_id] = (repo, token)
        if replaced is not None:
            await self._revoke_quietly(*replaced)

    async def release_run_token(self, run_id: int) -> None:
        held = self._run_tokens.pop(run_id, None)
        if held is not None:
            await self._revoke_quietly(*held)

    async def release_run_tokens_except(self, repo: str | None, keep: frozenset[int]) -> int:
        """Revoke every token held for a run on `repo` (None: any) that is not in `keep`; how
        many. Scoped to the repo: one client can serve several projects, whose runs `keep` does
        not name."""
        gone = [
            run_id
            for run_id, (held_repo, _) in self._run_tokens.items()
            if run_id not in keep and (repo is None or held_repo.lower() == repo.lower())
        ]
        for run_id in gone:
            await self.release_run_token(run_id)
        return len(gone)

    async def _revoke_quietly(self, repo: str, token: SecretStr) -> None:
        """Best effort: a token left alive dies within its hour, and a run's end must not wait."""
        try:
            await self.revoke_run_token(token, repo=repo)
        except Exception:
            logger.warning("could not revoke a run's GitHub token on %s", repo, exc_info=True)

    async def revoke_run_token(self, token: SecretStr, *, repo: str) -> None:
        """Revoke a minted run token, authenticated by the token itself, once and briefly: it
        spends the installation's limit, and a tick waits on it. GitHub answers 204, or 401 for
        a token already dead; either way it no longer works."""
        limit = self._backoff_key(repo)
        self._check_backoff(limit)
        async with GitHub(
            token.get_secret_value(),
            base_url=self._api_url,
            async_transport=self._transport,
            ssl_verify=self._verify,
            timeout=REVOKE_TIMEOUT,
            auto_retry=False,
        ) as gh:
            try:
                await gh.rest.apps.async_revoke_installation_access_token()
            except RequestFailed as exc:
                if exc.response.status_code != 401:
                    raise

    async def mint_read_token(self, repos: Sequence[str]) -> ReadToken:
        """A read-only token over `repos`, one installation's, for the assistant (§7.18). Never
        cached here: the assistant's process caches what the API hands it."""
        if not repos:
            raise ValueError("a read token names at least one repository")
        if len(repos) > MAX_TOKEN_REPOS:
            raise ValueError(
                f"a read token names at most {MAX_TOKEN_REPOS} repositories; got {len(repos)}"
            )
        owners = sorted({split_repo(repo)[0].lower() for repo in repos})
        if len(owners) != 1:
            raise ValueError(f"a read token covers one installation's account; got {owners}")
        token, expires_at = await self._mint_scoped(repos, READ_PERMISSIONS)
        return ReadToken(token=token, expires_at=expires_at, repos=tuple(repos))

    async def confirm_repositories(self) -> None:
        """Ask GitHub, as the shared App, whether each repository of this connection is what it
        says: on a live installation of this App that belongs to its owner, and the ID still under
        its name. `RepositoryNotProven` when one is not."""
        connection, _key = self._require_app()
        by_owner: dict[str, list[str]] = {}
        for repo in connection.repositories:
            by_owner.setdefault(split_repo(repo)[0].lower(), []).append(repo)
        for owner, repos in by_owner.items():
            installation = await self.installation_for(repos[0])
            with _app_credential_faults_named(shared=self._shared):
                async with self._app_api() as app:
                    found = (await app.rest.apps.async_get_installation(installation)).json()
            account = found.get("account") or {}
            if str(found.get("app_id")) != connection.app_id:
                raise RepositoryNotProven(f"The installation on {owner} is another App's")
            if found.get("suspended_at") is not None:
                raise RepositoryNotProven(f"The Factorial GitHub App is suspended on {owner}")
            if str(account.get("login") or "").lower() != owner:
                raise RepositoryNotProven(f"The installation is not on {owner}")
            await self._mint_scoped(repos, {"metadata": "read"})

    async def _mint_scoped(
        self, repos: Sequence[str], permissions: Mapping[str, str]
    ) -> tuple[SecretStr, datetime]:
        """A token on `repos`, all under one owner, with exactly `permissions`, or
        `TokenScopeNotGranted`."""
        proven = self._proven(repos) if self._shared else {}
        installation = await self.installation_for(repos[0])
        target = ", ".join(repos)
        scope: dict[str, Any] = (
            {"repository_ids": sorted(proven.values())}
            if self._shared
            else {"repositories": [split_repo(repo)[1] for repo in repos]}
        )
        with _app_credential_faults_named(shared=self._shared):
            async with self._app_api() as app:
                resp = await app.rest.apps.async_create_installation_access_token(
                    installation,
                    **scope,
                    # UNCHECKED at the type level: `AppPermissionsType` is a TypedDict of literal
                    # levels and a `Mapping[str, str]` cannot be proven to satisfy it. A scope
                    # name this cast smuggles through is dropped client-side — githubkit
                    # re-validates the body against `AppPermissions`, which ignores extra keys —
                    # so it never reaches GitHub, cannot come back in the reply, and
                    # `check_granted` fails the mint. Fail-closed, but it means the pinned
                    # `githubkit-schemas` version bounds the scopes this factory can request at
                    # all: a name added to `PERMISSION_SCOPES` ahead of a schemas bump widens no
                    # token, it just makes every mint that asks for it fail.
                    permissions=cast("AppPermissionsType", dict(permissions)),
                )
        minted = resp.parsed_data
        if self._shared:
            check_repositories(proven, minted.repositories)
        granted = granted_permissions(minted.permissions)
        if violations := check_granted(permissions, granted):
            raise TokenScopeNotGranted(
                f"GitHub minted a token for {target} that does not match the request: "
                + "; ".join(violations)
                + f" (requested: {format_scopes(permissions)};"
                + f" granted: {format_scopes(granted)})"
            )
        logger.debug(
            "minted a token for %s: requested %s, granted %s",
            target,
            format_scopes(permissions),
            format_scopes(granted),
        )
        return SecretStr(minted.token), parse_expiry(minted.expires_at)
