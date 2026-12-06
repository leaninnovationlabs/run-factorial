"""A project's own GitHub credentials: non-secret fields in `project.settings["github"]`, secrets
in the project's encrypted `secret` rows.

Unlike GitLab's `settings_for_project`, nothing falls back to a deployment-wide credential: a
project without a complete connection reads as None and its GitHub work waits. Mode `factorial`
is chosen, never fallen back to: its key is the deployment's App, which reaches every
installation, so the project's authority is `repositories`, the repository IDs a person proved.
A project with a repository outside them reads as None, and the client refuses any other.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import Project, TicketSource, TicketSourceKind
from orchestrator.forge.host import GITHUB_ORIGIN, ForgeHost, github_host
from orchestrator.forge.hosts import HostRefused, checked_github_host
from orchestrator.secrets import store
from orchestrator.settings import GitHubAppSettings, get_settings

__all__ = [
    "CONNECTION_SECRETS",
    "PRIVATE_KEY_SECRET",
    "TOKEN_SECRET",
    "WEBHOOK_SECRET",
    "GitHubConnection",
    "connection_for_project",
    "copied_deployment_app",
    "github_bag",
    "github_repos",
    "has_connection",
    "names_deployment_app",
    "project_bot_login",
    "proved_repositories",
    "shared_app_missing",
    "webhook_names_deployment_app",
]

logger = logging.getLogger(__name__)

PRIVATE_KEY_SECRET: Final = "GITHUB_CONNECTION_PRIVATE_KEY"
WEBHOOK_SECRET: Final = "GITHUB_CONNECTION_WEBHOOK_SECRET"
TOKEN_SECRET: Final = "GITHUB_CONNECTION_TOKEN"
CONNECTION_SECRETS: Final = frozenset({PRIVATE_KEY_SECRET, WEBHOOK_SECRET, TOKEN_SECRET})


@dataclass(frozen=True)
class GitHubConnection:
    mode: Literal["app", "token", "factorial"]
    app_id: str
    private_key: SecretStr | None
    token: SecretStr | None
    webhook_secret: SecretStr | None
    bot_login: str
    #: Owner login to installation id.
    installations: Mapping[str, int]
    #: Where the credentials go: checked by `connection_for_project` before it is built.
    host: ForgeHost = field(default_factory=lambda: github_host(None))
    #: `factorial` only: lower-cased full name to repository ID, the repositories a person proved.
    repositories: Mapping[str, int] = field(default_factory=dict[str, int])
    #: `factorial` only: the one of them, lower-cased, that a run may write to.
    code_repository: str = ""

    @property
    def fingerprint(self) -> str:
        """Changes when any credential does, without holding one: a cache keyed on it drops a
        client built from the old key or token."""
        parts = [
            self.mode,
            self.app_id,
            self.private_key.get_secret_value() if self.private_key else "",
            self.token.get_secret_value() if self.token else "",
            ",".join(f"{owner}={n}" for owner, n in sorted(self.installations.items())),
            self.host.api_url,
            self.host.ca_pem or "",
        ]
        if self.mode == "factorial":
            # Every such project holds one key, so this is what keeps their clients, and the
            # tokens and files each client caches, apart.
            parts.append(",".join(f"{repo}={n}" for repo, n in sorted(self.repositories.items())))
            parts.append(self.code_repository)
        return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


_CLIENT_ID = re.compile(r"Iv\d+\.?[a-z0-9]+", re.IGNORECASE | re.ASCII)


def names_deployment_app(app_id: str, app: GitHubAppSettings) -> bool:
    """Whether what a project stores as its App ID may be the deployment's App. GitHub signs an
    App in by its ID or by a client ID, and only GitHub can read the second, so any text that is
    no number counts until `GET /app` says."""
    if not app.configured:
        return False
    text = app_id.strip()
    if text.isascii() and text.isdigit():
        return text.lstrip("0") == app.app_id.lstrip("0")
    return True


def webhook_names_deployment_app(app_id: str, app: GitHubAppSettings) -> bool:
    """`names_deployment_app` for a webhook's URL, which no key can settle: another App's client
    ID there is another App's, so its projects keep their deliveries. It decides who is woken,
    never what a key reaches."""
    text = app_id.strip()
    if _CLIENT_ID.fullmatch(text):
        return app.configured and text.casefold() == app.client_id.strip().casefold()
    return names_deployment_app(app_id, app)


def copied_deployment_app(connection: GitHubConnection) -> str | None:
    """The deployment's App ID when a project's own `app` connection may hold that App, whose one
    key reaches every customer's installation. A subdomain of github.com may be github.com by
    another name."""
    if connection.mode != "app":
        return None
    host = connection.host.git_host.lower().partition(":")[0].rstrip(".")
    if host != "github.com" and not host.endswith(".github.com"):
        return None
    app = get_settings().github_app
    return app.app_id.lstrip("0") if names_deployment_app(connection.app_id, app) else None


def github_bag(project: Project) -> dict[str, Any]:
    settings = project.settings if isinstance(project.settings, dict) else {}
    bag = settings.get("github")
    return bag if isinstance(bag, dict) else {}


def project_bot_login(project: Project) -> str:
    """The login the project's GitHub work acts as. Read from the project, never from a pooled
    client's `connection`: the pool shares one client across projects with different logins. In
    mode `factorial` it is the deployment App's, from its settings, so renaming the App is one
    edit; empty in a process that holds no App settings, as the assistant's."""
    if github_bag(project).get("mode") == "factorial":
        return get_settings().github_app.bot_login
    return str(github_bag(project).get("bot_login") or "")


async def github_repos(session: AsyncSession, project: Project) -> list[str]:
    """The repositories the project's GitHub work reaches: its own, then its GitHub intake repo
    when that is another. The source's columns, not its row: a row this session loaded earlier
    would answer as it was then."""
    repos = [project.github_repo]
    source = (
        await session.execute(
            select(TicketSource.kind, TicketSource.external_ref).where(
                TicketSource.project_id == project.id
            )
        )
    ).first()
    if (
        source is not None
        and source.kind == TicketSourceKind.GITHUB
        and source.external_ref
        and source.external_ref.lower() != project.github_repo.lower()
    ):
        repos.append(source.external_ref)
    return repos


@dataclass(frozen=True)
class _Proved:
    code: str
    repositories: dict[str, int]
    installations: dict[str, int]


async def _proved(session: AsyncSession, project: Project) -> _Proved | None:
    """The stored half of a `factorial` connection, which needs no secret to judge: on github.com,
    each repository the project reaches is the one the person chose for that role, and proved.
    By role, not by membership: choosing a repository as the ticket source is no leave to push
    code to it, though the assistant's read token covers its contents too; and any member who
    manages projects can move `github_repo` onto it."""
    bag = github_bag(project)
    if bag.get("mode") != "factorial":
        return None
    if github_host(project.settings).web_origin != GITHUB_ORIGIN or bag.get("ca_bundle"):
        logger.warning("project %s: mode factorial is github.com only", project.id)
        return None
    repositories = {name.lower(): n for name, n in _ids(bag.get("repositories")).items()}
    installations = {o.lower(): n for o, n in _ids(bag.get("installations")).items()}
    code, *intake = [repo.lower() for repo in await github_repos(session, project)]
    if code != _chosen_name(bag, "code_repository"):
        return None
    if any(name != _chosen_name(bag, "intake_repository") for name in intake):
        return None
    names = [code, *intake]
    if any(n not in repositories or n.partition("/")[0] not in installations for n in names):
        return None
    return _Proved(
        code,
        {name: repositories[name] for name in names},
        {owner: installations[owner] for owner in {n.partition("/")[0] for n in names}},
    )


async def proved_repositories(session: AsyncSession, project: Project) -> Mapping[str, int]:
    """The repositories a `factorial` project reaches now, lower-cased name to proved ID; empty
    for one that is held, and for any other mode."""
    proved = await _proved(session, project)
    return proved.repositories if proved is not None else {}


def _chosen_name(bag: dict[str, Any], key: str) -> str | None:
    value = bag.get(key)
    return value.lower() if isinstance(value, str) and value else None


def _ids(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(owner): n
        for owner, n in raw.items()
        if isinstance(n, int) and not isinstance(n, bool)
    }


def shared_app_missing(project: Project) -> bool:
    """A `factorial` project on a deployment whose App is not set up, an operator's fix and not
    the project's. Never true in a process with no master key, which is not given the App."""
    settings = get_settings()
    return (
        github_bag(project).get("mode") == "factorial"
        and bool(settings.master_key.get_secret_value())
        and not settings.github_app.configured
    )


async def has_connection(session: AsyncSession, project: Project) -> bool:
    """Whether `connection_for_project` finds the credential its mode needs, from the secrets'
    names alone, for a reader that holds no master key. Mode `factorial` stores no secret: the
    proof is judged from the row, and the deployment's App only by a process with a master key,
    since the assistant's is given neither."""
    bag = github_bag(project)
    if bag.get("mode") == "factorial":
        return not shared_app_missing(project) and (await _proved(session, project)) is not None
    names = set(await store.list_names(session, project.id))
    match bag.get("mode"):
        case "app":
            return bool(str(bag.get("app_id") or "").strip()) and PRIVATE_KEY_SECRET in names
        case "token":
            return TOKEN_SECRET in names
        case _:
            return False


async def _factorial_connection(session: AsyncSession, project: Project) -> GitHubConnection | None:
    """No project secret is read: the App's webhook secret is the deployment's, and a delivery
    at the project's own URL verifies against nothing. The App's URL judges them
    (`api.routes.webhooks`)."""
    app = get_settings().github_app
    if not app.configured:
        return None
    proved = await _proved(session, project)
    if proved is None:
        return None
    return GitHubConnection(
        mode="factorial",
        app_id=app.app_id,
        private_key=app.private_key,
        token=None,
        webhook_secret=None,
        bot_login=app.bot_login,
        installations=proved.installations,
        host=github_host(None),
        repositories=proved.repositories,
        code_repository=proved.code,
    )


async def connection_for_project(
    session: AsyncSession, project: Project, *, with_webhook_secret: bool = False
) -> GitHubConnection | None:
    """The project's connection, its secrets read in one query. The webhook secret is read only
    `with_webhook_secret`, for the routes that verify a delivery; everyone else's is None. None
    too when the project names a GitHub host it may not (`forge.hosts`); `HostLookupFailed`
    when that host's lookup did not answer."""
    bag = github_bag(project)
    mode = bag.get("mode")
    if mode == "factorial":
        return await _factorial_connection(session, project)
    app_id = str(bag.get("app_id") or "").strip() if mode == "app" else ""
    if mode not in ("app", "token") or (mode == "app" and not app_id):
        return None
    try:
        host = await checked_github_host(project.settings)
    except HostRefused as exc:
        logger.warning("project %s names a GitHub host it may not use: %s", project.id, exc)
        return None
    credential = PRIVATE_KEY_SECRET if mode == "app" else TOKEN_SECRET
    names = {credential, WEBHOOK_SECRET} if with_webhook_secret else {credential}
    found = await store.get_many(session, project.id, names)
    secret = found.get(credential)
    if secret is None or not secret.get_secret_value():
        return None
    if mode == "app":
        key, token, installations = secret, None, _ids(bag.get("installations"))
    else:
        key, token, installations = None, secret, {}
    return GitHubConnection(
        mode=mode,
        app_id=app_id,
        private_key=key,
        token=token,
        webhook_secret=found.get(WEBHOOK_SECRET),
        bot_login=project_bot_login(project),
        installations=installations,
        host=host,
    )
