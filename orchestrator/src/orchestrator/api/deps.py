"""Request-scoped FastAPI dependencies: the session, the settings, the GitHub readers and
writers the routes use, and the runtime adapter a transcript reads through.

Every GitHub reader and writer is the project's own: `github_for` resolves its connection
(`github/pool.py`), and a project with none has no GitHub.

Each is an indirection so tests can override these symbols without reaching into
`orchestrator.db.session`, `orchestrator.settings` or GitHub.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import lru_cache, partial
from pathlib import Path
from typing import Annotated, Final, Literal, Protocol

import httpx
from fastapi import Depends, HTTPException, Request, status
from fastapi import Path as PathParam
from githubkit.exception import RequestFailed
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_object_session

from orchestrator.adapters.bindings import ProjectBindings, TrackerPort
from orchestrator.adapters.display import GITHUB_NOT_CONNECTED, GITLAB_NOT_CONFIGURED
from orchestrator.adapters.registry import (
    ForgeFactory,
    TrackerFactory,
    host_registries,
    project_display,
    project_forge,
    resolve_project_bindings,
    tracker_kind_for,
    unbound_reason,
)
from orchestrator.api.runtimes_probe import TIMEOUT_SECONDS as PROBE_TIMEOUT_SECONDS
from orchestrator.api.services.errors import Invalid
from orchestrator.db.models import (
    Organization,
    Project,
    Runtime,
    StepRun,
    Ticket,
)
from orchestrator.db.session import session_scope
from orchestrator.factorial import CONFIG_BRANCH, DEFAULT_CONFIG_DIR, RepoConfigSource
from orchestrator.factorial.runtimes import SLUG_RE
from orchestrator.forge.config_branch import ConfigBranchRules
from orchestrator.forge.host import tls_verify as forge_tls_verify
from orchestrator.github import (
    GitHubClient,
    InstallationAccess,
    IssueState,
    RepoContents,
    StateSource,
    commit_config_files,
    config_branch_rules,
    repo_branch_protection,
    seed_config_branch,
)
from orchestrator.github.app_owner import AppOwner, deployment_app_owner
from orchestrator.github.client import ReadToken
from orchestrator.github.connection import GitHubConnection, github_repos, project_bot_login
from orchestrator.github.errors import split_repo
from orchestrator.github.pool import pool
from orchestrator.github.read_token import read_token_for
from orchestrator.gitlab.client import GitLabClient, tls_verify
from orchestrator.mail import Mailer, mailer
from orchestrator.settings import GitLabSettings, Settings, get_settings
from orchestrator.worker.context import ProjectGitHub, adapter_options
from orchestrator.worker.runtime_adapters import (
    RuntimeAdapters,
    RuntimeRefused,
    registry_build,
    spawned_kind,
)
from runtime.adapters.codex_cli.login import LoginChild, start_device_login
from runtime.contract import AdapterUnavailable, RuntimeAdapter

__all__ = [
    "GITHUB_NOT_CONNECTED",
    "GITLAB_NOT_CONFIGURED",
    "NO_STORE",
    "AccessReader",
    "AccessReaderDep",
    "AccountSessions",
    "AccountSessionsDep",
    "ApiGitHub",
    "AppOwnerDep",
    "ConfigBranchReader",
    "ConfigBranchReaderDep",
    "ConfigBranchSeeder",
    "ConfigBranchSeederDep",
    "ConfigCommitWriter",
    "ConfigCommitWriterDep",
    "ConfigSourceDep",
    "ConfigSourceOptionalDep",
    "GitHubFor",
    "GitHubForDep",
    "GitHubProxyHttp",
    "GitHubProxyHttpDep",
    "GitLabProxyHttp",
    "GitLabProxyHttpDep",
    "IssueReader",
    "IssueReaderDep",
    "LabelReader",
    "LabelReaderDep",
    "LabelWriter",
    "LabelWriterDep",
    "LoginRunner",
    "LoginRunnerDep",
    "LoginSessions",
    "LoginSessionsDep",
    "MailerDep",
    "OrganizationDep",
    "PageBlobs",
    "PageBlobsDep",
    "PageBlobsFor",
    "ProbeHttpDep",
    "ProtectionReader",
    "ProtectionReaderDep",
    "ReadTokenMinter",
    "ReadTokenMinterDep",
    "RepoReader",
    "RepoReaderDep",
    "RunObserver",
    "RunObserverDep",
    "RuntimeAdapterDep",
    "SessionDep",
    "SettingsDep",
    "TrackerDep",
    "WorkflowsReader",
    "WorkflowsReaderDep",
    "access_reader_dependency",
    "access_reader_for",
    "account_sessions_dependency",
    "app_owner_dependency",
    "config_branch_reader_dependency",
    "config_branch_seeder_dependency",
    "config_commit_writer_dependency",
    "config_source_dependency",
    "config_source_optional_dependency",
    "get_db_session",
    "github_config_source",
    "github_for",
    "github_for_dependency",
    "github_proxy_http_dependency",
    "gitlab_proxy_http_dependency",
    "issue_reader_dependency",
    "label_reader_dependency",
    "label_writer_dependency",
    "login_runner_dependency",
    "login_sessions_dependency",
    "mailer_dependency",
    "organization_dependency",
    "organization_path",
    "page_blobs_dependency",
    "probe_http_dependency",
    "project_config_commit_writer",
    "project_github",
    "project_gitlab",
    "protection_reader_dependency",
    "read_bindings",
    "read_token_minter_dependency",
    "read_tracker",
    "repo_reader_dependency",
    "repo_reader_over",
    "run_observer_dependency",
    "runtime_adapter_dependency",
    "settings_dependency",
    "tracker_dependency",
    "workflows_reader_dependency",
]

log = logging.getLogger(__name__)

NO_STORE: Final[Mapping[str, str]] = {"Cache-Control": "no-store"}
PROXY_TIMEOUT_SECONDS: Final = 30.0


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """One unit of work per request."""
    async with session_scope() as session:
        yield session


def settings_dependency() -> Settings:
    """`get_settings` is `lru_cache`d, so this is a lookup, not a re-parse of the environment."""
    return get_settings()


SessionDep = Annotated[AsyncSession, Depends(get_db_session)]

#: A session for work that outlives the request that started it. The device-login watcher
#: stores a credential after the client may have gone, so it cannot ride a request's session.
LoginSessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def login_sessions_dependency() -> LoginSessions:
    return session_scope


LoginSessionsDep = Annotated[LoginSessions, Depends(login_sessions_dependency)]

#: A unit of work opened only when an access decision needs one: the SSO callback with multi-org
#: on, and the access guard for a person's request (`api.access`). A request's own session would
#: be a connection on every request, the many that need no decision included.
AccountSessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def account_sessions_dependency() -> AccountSessions:
    return session_scope


AccountSessionsDep = Annotated[AccountSessions, Depends(account_sessions_dependency)]
SettingsDep = Annotated[Settings, Depends(settings_dependency)]


def mailer_dependency(settings: SettingsDep) -> Mailer | None:
    """None without `FACTORIAL_MAIL__SMTP_HOST`; a test swaps in one that records."""
    return mailer(settings.mail)


MailerDep = Annotated[Mailer | None, Depends(mailer_dependency)]


def organization_path(
    org: Annotated[str, PathParam(description="The organization's slug.", pattern=SLUG_RE.pattern)],
) -> None:
    """Declares `{org}` on the router mounted at `/orgs/{org}`, so it is validated and documented
    once rather than on every route beneath it."""


async def organization_dependency(request: Request, session: SessionDep) -> Organization:
    """The organization a collection route acts in: the path's `{org}` slug (tech-stack decision
    68). An unknown slug is a 404, never a fall back to the default."""
    slug = request.path_params["org"]
    organization = (
        await session.execute(select(Organization).where(Organization.slug == slug))
    ).scalar_one_or_none()
    if organization is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Organization {slug!r} not found.")
    return organization


OrganizationDep = Annotated[Organization, Depends(organization_dependency)]


@dataclass(frozen=True, slots=True)
class ApiGitHub:
    """One project's GitHub, as the API's routes and the MCP tools reach it."""

    client: GitHubClient
    contents: RepoContents
    #: The comment predicates' author fence for this project's pending issues.
    bot_login: str


async def github_for(session: AsyncSession, project: Project) -> ApiGitHub | None:
    """The project's own connection; None without one."""
    client = await pool().for_project(session, project)
    if client is None:
        return None
    return ApiGitHub(
        client=client, contents=pool().contents(client), bot_login=project_bot_login(project)
    )


#: `project -> its GitHub, or None`. Every per-project GitHub dependency resolves through this
#: one, so a test stands in a single answer for all of them.
GitHubFor = Callable[[Project], Awaitable[ApiGitHub | None]]


def github_for_dependency(session: SessionDep) -> GitHubFor:
    """Once per project per request: a readiness read resolves it for six probes, and each
    resolution decrypts the project's credential."""
    found: dict[int, ApiGitHub | None] = {}

    async def resolve(project: Project) -> ApiGitHub | None:
        if project.id not in found:
            found[project.id] = await github_for(session, project)
        return found[project.id]

    return resolve


GitHubForDep = Annotated[GitHubFor, Depends(github_for_dependency)]


def _session_of(project: Project) -> AsyncSession:
    session = async_object_session(project)
    if session is None:
        raise RuntimeError(f"project {project.id} is not attached to a session")
    return session


async def project_github(project: Project) -> ApiGitHub | None:
    """`github_for` in the session that loaded `project`: the shape of the MCP ports
    (`McpDeps`), which hold no session of their own."""
    return await github_for(_session_of(project), project)


async def project_gitlab(project: Project) -> GitLabClient | None:
    """The project's GitLab client in the session that loaded it; None unconfigured."""
    from orchestrator.gitlab.project_client import client_for_project

    return await client_for_project(_session_of(project), project)


async def github_config_source(project: Project) -> RepoConfigSource | None:
    """The project's GitHub config reader. The MCP tools pick the forge themselves
    (`forge_config_source`)."""
    github = await project_github(project)
    return None if github is None else RepoConfigSource(github.contents)


async def _forge_clients(
    session: AsyncSession, project: Project | None, github_for: GitHubFor
) -> tuple[GitLabClient | None, ApiGitHub | None]:
    """`(gitlab, None)` on a GitLab project and `(None, github)` on a GitHub one, never the
    other host's. Both are None when the project's forge is not configured."""
    from orchestrator.gitlab.project_client import client_for_project

    if project is None:
        return None, None
    if await project_forge(session, project) == "gitlab":
        return await client_for_project(session, project), None
    return None, await github_for(project)


async def project_config_commit_writer(project: Project) -> ConfigCommitWriter | None:
    """`config_commit_writer_dependency` in the session that loaded `project`."""
    from orchestrator.gitlab.files_commit import commit_config_files as gitlab_commit

    gitlab, github = await _forge_clients(_session_of(project), project, project_github)
    if gitlab is not None:
        return partial(gitlab_commit, gitlab)
    return None if github is None else partial(commit_config_files, github.client)


#: `(client, one owner's repos) -> a read-only token over the ones its installation holds`
#: (design.md §7.18). A callable rather than the mint, so a stand-in needs no githubkit call
#: chain.
ReadTokenMinter = Callable[[GitHubClient, Collection[str]], Awaitable[ReadToken]]


def read_token_minter_dependency() -> ReadTokenMinter:
    return read_token_for


ReadTokenMinterDep = Annotated[ReadTokenMinter, Depends(read_token_minter_dependency)]


#: `(a project's GitHub connection) -> the client the assistant's read proxy calls GitHub with`.
GitHubProxyHttp = Callable[[GitHubConnection], httpx.AsyncClient]


def github_proxy_http_dependency() -> GitHubProxyHttp:
    """A factory rather than a client: the upstream is the connection's checked host, never
    anything the request names."""

    def open_client(connection: GitHubConnection) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=connection.host.api_url,
            timeout=PROXY_TIMEOUT_SECONDS,
            follow_redirects=False,
            verify=forge_tls_verify(connection.host),
        )

    return open_client


GitHubProxyHttpDep = Annotated[GitHubProxyHttp, Depends(github_proxy_http_dependency)]

#: `(a project's GitLab settings) -> the client the assistant's GitLab read proxy calls it with`.
GitLabProxyHttp = Callable[[GitLabSettings], httpx.AsyncClient]


def gitlab_proxy_http_dependency() -> GitLabProxyHttp:
    """A factory rather than a client: each project names its own host and CA."""

    def open_client(gitlab: GitLabSettings) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=gitlab.api_url,
            timeout=PROXY_TIMEOUT_SECONDS,
            follow_redirects=False,
            verify=tls_verify(gitlab),
        )

    return open_client


GitLabProxyHttpDep = Annotated[GitLabProxyHttp, Depends(gitlab_proxy_http_dependency)]


async def _ticket_project(session: AsyncSession, ticket_id: int) -> Project | None:
    return (
        await session.execute(
            select(Project)
            .join(Ticket, Ticket.project_id == Project.id)
            .where(Ticket.id == ticket_id)
        )
    ).scalar_one_or_none()


async def _not_configured(session: AsyncSession, project: Project | None) -> str:
    """The 503's detail: which host this project's forge reads go to, and that it is unset."""
    if project is None:
        return GITHUB_NOT_CONNECTED
    return (await project_display(session, project)).unconfigured


async def _config_source_for_request(
    session: AsyncSession, project_id: int, github_for: GitHubFor
) -> RepoConfigSource | None:
    from orchestrator.gitlab.project_client import config_source_for

    project = await session.get(Project, project_id)
    if project is None:
        return None
    github = await github_for(project)
    return await config_source_for(
        session, project, github=None if github is None else RepoConfigSource(github.contents)
    )


async def config_source_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> RepoConfigSource:
    """Fail closed when the forge this project reads config from is not configured.

    Without credentials the source would raise from deep inside the forge client, indistinguishable
    from "that repo has no `.factorial/`". A 503 naming the missing configuration is the honest
    answer.
    A GitLab project does not require a GitHub connection.
    """
    source = await _config_source_for_request(session, project_id, github_for)
    if source is None:
        detail = await _not_configured(session, await session.get(Project, project_id))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)
    return source


ConfigSourceDep = Annotated[RepoConfigSource, Depends(config_source_dependency)]


async def config_source_optional_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> RepoConfigSource | None:
    """The fail-open counterpart of `config_source_dependency`, for best-effort readiness probes.

    A probe is decoration on a request that is otherwise pure database, so an unconfigured forge is
    `None` here and the probe degrades to "not checked" rather than refusing the read.
    """
    return await _config_source_for_request(session, project_id, github_for)


ConfigSourceOptionalDep = Annotated[
    RepoConfigSource | None, Depends(config_source_optional_dependency)
]

async def tracker_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> TrackerPort | None:
    """The project's tracker; None when it is not installed or not connected. Resolved once per
    request, so a route's label read and label write share it.

    A connection that fails to resolve (a credential that will not decrypt, say) is None too:
    the routes then answer as for a missing connection, never a 500. Only the exception's type
    is logged, since a tracker's may quote its credential.
    """
    project = await session.get(Project, project_id)
    if project is None:
        return None
    kind = await tracker_kind_for(session, project)
    try:
        return await read_tracker(session, project, kind, github_for)
    except Exception as exc:
        log.warning(
            "the %s tracker of project %s did not resolve (%s)",
            kind,
            project.id,
            type(exc).__name__,
        )
        return None


TrackerDep = Annotated[TrackerPort | None, Depends(tracker_dependency)]

#: `ref -> the label names the project's tracker defines there`. A callable rather than a port
#: so a stand-in needs no host.
LabelReader = Callable[[str], Awaitable[frozenset[str]]]


async def label_reader_dependency(tracker: TrackerDep) -> LabelReader | None:
    """`None` when this project's tracker is not connected — same fail-open contract as the
    optional source. Labels are the tracker's, so a GitLab project reads them with its project
    token and a tracker that is not the code host with its own connection."""
    return None if tracker is None else tracker.labels


LabelReaderDep = Annotated[LabelReader | None, Depends(label_reader_dependency)]

#: `repo -> workflow file names under .github/workflows on the default branch`. Same
#: callable-not-client shape as `LabelReader`; consumed only by the `ci_workflows` readiness
#: row, which is why a repo with no such directory answers `()` rather than raising.
WorkflowsReader = Callable[[str], Awaitable[tuple[str, ...]]]


async def workflows_reader_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> WorkflowsReader | None:
    """`None` when this project's forge is not configured — same fail-open contract as the
    optional source. A GitLab project looks for its CI config file."""
    from orchestrator.gitlab.readiness import repo_ci_files

    gitlab, github = await _forge_clients(
        session, await session.get(Project, project_id), github_for
    )
    if gitlab is not None:
        return partial(repo_ci_files, gitlab)
    if github is None:
        return None
    contents = github.contents

    async def read(repo: str) -> tuple[str, ...]:
        sha = await contents.resolve_ref(repo, await contents.default_branch(repo))
        entries = await contents.list_dir(repo, ".github/workflows", sha)
        # Actions reads only .yml/.yaml files at the top of the directory; so does this.
        return tuple(
            sorted(
                entry.name
                for entry in entries
                if entry.type == "file" and entry.name.endswith((".yml", ".yaml"))
            )
        )

    return read


WorkflowsReaderDep = Annotated[WorkflowsReader | None, Depends(workflows_reader_dependency)]

#: `(repo, blob sha) -> bytes`: a page's content (`api/routes/pages.py`, decision 58).
PageBlobs = Callable[[str, str], Awaitable[bytes]]
#: `project -> its PageBlobs, or None without a connection` (the page route answers 503).
PageBlobsFor = Callable[[Project], Awaitable[PageBlobs | None]]


def page_blobs_dependency(github_for: GitHubForDep) -> PageBlobsFor:
    """Resolved by the route after it has checked the link, so an unsigned request reads no
    connection."""

    async def blobs_for(project: Project) -> PageBlobs | None:
        github = await github_for(project)
        return None if github is None else github.contents.read_blob

    return blobs_for


PageBlobsDep = Annotated[PageBlobsFor, Depends(page_blobs_dependency)]


class ProtectionProfile(Protocol):
    """What readiness reads of a default branch's protection, on either forge."""

    @property
    def branch(self) -> str: ...
    @property
    def protected(self) -> bool: ...
    @property
    def requires_codeowners(self) -> bool: ...
    def shortfalls(self) -> tuple[str, ...]: ...


#: `repo -> its default branch's protection`. Same callable-not-client shape as `LabelReader`.
ProtectionReader = Callable[[str], Awaitable[ProtectionProfile]]


async def protection_reader_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> ProtectionReader | None:
    """`None` when this project's forge is not configured. Configured is not the same as
    *permitted*: reading GitHub protection needs `administration: read`, which the installation
    may not hold, and that comes back as a 403 from the reader rather than a `None` here. Both
    degrade to "not checked" — the checklist must never report an unreadable branch as an
    unprotected one. A GitLab project reads protected branches with the project token."""
    from orchestrator.gitlab.readiness import repo_branch_protection as gitlab_protection

    gitlab, github = await _forge_clients(
        session, await session.get(Project, project_id), github_for
    )
    if gitlab is not None:
        return partial(gitlab_protection, gitlab)
    return None if github is None else partial(repo_branch_protection, github.client)


ProtectionReaderDep = Annotated[ProtectionReader | None, Depends(protection_reader_dependency)]

#: `(ref, name, colour, description) -> None`. The one tracker-side write the checklist offers.
LabelWriter = Callable[[str, str, str, str], Awaitable[None]]


async def label_writer_dependency(tracker: TrackerDep) -> LabelWriter | None:
    """`None` when this project's tracker is not connected; the route then refuses rather than
    pretending."""
    return None if tracker is None else tracker.create_label


LabelWriterDep = Annotated[LabelWriter | None, Depends(label_writer_dependency)]

#: `(repo, branch, base_sha, files, message, record) -> the new commit's sha`, fast-forwarded onto
#: `branch`; `record` is awaited with the sha before the ref moves. Raises `ConfigBranchMoved`.
#: A `None` body deletes the path. Containment is the caller's job, and there are two callers: a
#: config commit, whose every path `assemble()` proves in the same request (tech-stack decision
#: 33, design.md §7.7), and a restore, whose every path comes from the two listings the server
#: reads (decision 93).
ConfigCommitWriter = Callable[
    [str, str, str, Mapping[str, str | None], str, Callable[[str], Awaitable[None]]],
    Awaitable[str],
]


async def config_commit_writer_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> ConfigCommitWriter | None:
    """The forge that receives the dashboard's config commit.

    A GitLab project commits with the project token. `None` means that forge is not
    configured; the route refuses rather than pretending the write happened.
    """
    from orchestrator.gitlab.files_commit import commit_config_files as gitlab_commit

    gitlab, github = await _forge_clients(
        session, await session.get(Project, project_id), github_for
    )
    if gitlab is not None:
        return partial(gitlab_commit, gitlab)
    return None if github is None else partial(commit_config_files, github.client)


ConfigCommitWriterDep = Annotated[
    ConfigCommitWriter | None, Depends(config_commit_writer_dependency)
]

#: `(repo, record) -> the sha of the commit a new, empty config branch points at`;
#: `record` is awaited with that sha before the branch exists. Raises `ConfigBranchExists`.
ConfigBranchSeeder = Callable[[str, Callable[[str], Awaitable[None]]], Awaitable[str]]


async def config_branch_seeder_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> ConfigBranchSeeder | None:
    """`None` when the forge this project writes config to is not configured."""
    from orchestrator.gitlab.files_commit import seed_config_branch as gitlab_seed

    gitlab, github = await _forge_clients(
        session, await session.get(Project, project_id), github_for
    )
    if gitlab is not None:

        async def seed(repo: str, record: Callable[[str], Awaitable[None]]) -> str:
            return await gitlab_seed(gitlab, repo, CONFIG_BRANCH, DEFAULT_CONFIG_DIR, record)

        return seed
    if github is None:
        return None
    client = github.client

    async def seed(repo: str, record: Callable[[str], Awaitable[None]]) -> str:
        return await seed_config_branch(client, repo, CONFIG_BRANCH, DEFAULT_CONFIG_DIR, record)

    return seed


ConfigBranchSeederDep = Annotated[
    ConfigBranchSeeder | None, Depends(config_branch_seeder_dependency)
]

#: `repo -> the config branch's rules, or None when the branch does not exist`.
ConfigBranchReader = Callable[[str], Awaitable[ConfigBranchRules | None]]


async def config_branch_reader_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> ConfigBranchReader | None:
    """`None` when the forge this project reads config from is not configured."""
    from orchestrator.gitlab.files_commit import config_branch_rules as gitlab_rules

    gitlab, github = await _forge_clients(
        session, await session.get(Project, project_id), github_for
    )
    if gitlab is not None:

        async def read(repo: str) -> ConfigBranchRules | None:
            return await gitlab_rules(gitlab, repo, CONFIG_BRANCH)

        return read
    if github is None:
        return None
    client = github.client

    async def read(repo: str) -> ConfigBranchRules | None:
        return await config_branch_rules(client, repo, CONFIG_BRANCH)

    return read


ConfigBranchReaderDep = Annotated[
    ConfigBranchReader | None, Depends(config_branch_reader_dependency)
]

@dataclass(frozen=True, slots=True)
class AccessReader:
    """What the `app_access` row reads of one project's reach: an App's installation per repo,
    or what GitHub answers the stored token for each repo. Two seams, so token
    mode never reaches an App-only endpoint."""

    mode: Literal["app", "token", "factorial"]
    #: The project's own repo first, then its GitHub intake repo when that is another.
    repos: tuple[str, ...]
    #: App: the installation on the repo's owner, and whether the repo is inside it.
    installation: Callable[[str], Awaitable[InstallationAccess]]
    #: Token: GitHub's HTTP status for `GET /repos/{owner}/{repo}`.
    repo_status: Callable[[str], Awaitable[int]]


def access_reader_for(client: GitHubClient, repos: Sequence[str]) -> AccessReader:
    async def repo_status(repo: str) -> int:
        owner, name = split_repo(repo)
        api = await client.api(repo)
        try:
            return (await api.rest.repos.async_get(owner, name)).status_code
        except RequestFailed as exc:
            return exc.response.status_code

    connection = client.connection
    return AccessReader(
        mode=connection.mode if connection is not None else "app",
        repos=tuple(repos),
        installation=client.installation_access,
        repo_status=repo_status,
    )


async def access_reader_dependency(
    project_id: Annotated[int, PathParam(ge=1)],
    session: SessionDep,
    github_for: GitHubForDep,
) -> AccessReader | None:
    """`None` without a connection — which is itself the answer the row reports."""
    project = await session.get(Project, project_id)
    github = None if project is None else await github_for(project)
    if project is None or github is None:
        return None
    return access_reader_for(github.client, await github_repos(session, project))


AccessReaderDep = Annotated[AccessReader | None, Depends(access_reader_dependency)]

@dataclass(frozen=True, slots=True)
class IssueReader:
    """A ticket's tracker at the reference it keeps the ticket under: what the description route
    reads the ticket from, refuses a key by, and links to. A stand-in tracker needs no host."""

    tracker: TrackerPort
    tracker_ref: str

    async def __call__(self, key: str) -> IssueState | None:
        return await self.tracker.ticket(self.tracker_ref, key)


async def issue_reader_dependency(
    ticket_id: Annotated[int, PathParam()], session: SessionDep, github_for: GitHubForDep
) -> IssueReader | None:
    """The ticket's reader through its project's bindings; None when its tracker or forge is
    not connected."""
    project = await _ticket_project(session, ticket_id)
    bindings = None if project is None else await read_bindings(session, project, github_for)
    if bindings is None:
        return None
    return IssueReader(bindings.tracker, bindings.tracker_ref)


IssueReaderDep = Annotated[IssueReader | None, Depends(issue_reader_dependency)]

#: `ticket key -> the observer one worker tick builds`: the ticket at its tracker's reference,
#: the branches and pull requests at the project's repository, each read once. A stand-in is a
#: `SnapshotState`.
RepoReader = Callable[[str], StateSource]


def _observe(bindings: ProjectBindings, key: str) -> StateSource:
    """`bindings`' snapshot of `key`. A key its tracker never writes is the caller's 422; the
    adapter would raise it as a `ValueError`, a 500."""
    if bindings.tracker.keys.parse(key) != key:
        raise Invalid(f"Ticket key {key!r} is not an issue number.")
    return bindings.snapshot(key)


def repo_reader_over(bindings: ProjectBindings) -> RepoReader:
    return partial(_observe, bindings)


async def repo_reader_dependency(
    ticket_id: Annotated[int, PathParam()], session: SessionDep, github_for: GitHubForDep
) -> RepoReader:
    """Fail closed, as the issue read does: the restart preview's read is the request, and a
    preview with nothing to close or delete would read as a restart that loses nothing."""
    project = await _ticket_project(session, ticket_id)
    bindings = None if project is None else await read_bindings(session, project, github_for)
    if bindings is None:
        detail = (
            GITHUB_NOT_CONNECTED if project is None else await unbound_reason(session, project)
        )
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)
    return repo_reader_over(bindings)


RepoReaderDep = Annotated[RepoReader, Depends(repo_reader_dependency)]

def _registries(
    github_for: GitHubFor,
) -> tuple[dict[str, TrackerFactory], dict[str, ForgeFactory]]:
    async def github(_session: AsyncSession, found: Project) -> ProjectGitHub | None:
        api = await github_for(found)
        if api is None:
            return None
        return ProjectGitHub.over(api.client, api.contents, bot_login=api.bot_login)

    return host_registries(github)


async def read_bindings(
    session: AsyncSession, project: Project, github_for: GitHubFor
) -> ProjectBindings | None:
    """The project's tracker and forge over the API's GitHub reads, for reading only; None when
    either is not connected."""
    trackers, forges = _registries(github_for)
    return await resolve_project_bindings(session, project, trackers=trackers, forges=forges)


async def read_tracker(
    session: AsyncSession, project: Project, kind: str, github_for: GitHubFor
) -> TrackerPort | None:
    """The project's `kind` tracker alone, for a read that needs no code host; None when it is
    not installed or not connected."""
    factory = _registries(github_for)[0].get(kind)
    return None if factory is None else await factory(session, project)


#: `() -> what a worker tick observes of a run's ticket`, through its project's own tracker and
#: forge, GitHub or GitLab; None when either is not connected. Built on the first call, so a
#: read that needs no forge reaches none.
RunObserver = Callable[[], Awaitable[StateSource | None]]


def run_observer_dependency(
    step_run_id: Annotated[int, PathParam()], session: SessionDep, github_for: GitHubForDep
) -> RunObserver:
    async def observe() -> StateSource | None:
        row = (
            await session.execute(
                select(Ticket, Project)
                .join(Project, Project.id == Ticket.project_id)
                .join(StepRun, StepRun.ticket_id == Ticket.id)
                .where(StepRun.id == step_run_id)
            )
        ).one_or_none()
        if row is None:
            return None
        ticket, project = row
        bindings = await read_bindings(session, project, github_for)
        if bindings is None:
            return None
        return bindings.snapshot(ticket.external_key)

    return observe


RunObserverDep = Annotated[RunObserver, Depends(run_observer_dependency)]


@lru_cache(maxsize=1)
def _runtime_adapters() -> RuntimeAdapters:
    """The per-runtime adapter cache, built exactly as `worker.context.production_deps` builds
    the worker's, and process-wide for the same reason: an adapter holds supervisors, so one
    instance per runtime row, never one per request."""
    return RuntimeAdapters(registry_build(partial(adapter_options, get_settings())))


async def runtime_adapter_dependency(
    session: SessionDep, step_run_id: int | None = None
) -> RuntimeAdapter | None:
    """The substrate, for the one read the database cannot answer: a run's transcript
    (`runs.get_run_activity`), by THAT run's runtime and the kind its `agent_spawned` event
    recorded.

    `None` when there is no answer — no run, a run on no runtime, a runtime row since deleted,
    or one the cache refuses (logged) — so an API that is otherwise pure database still serves
    every other route; the route answers 503 itself.

    **This is the read path taking a dependency on the substrate**, which nothing else in the API
    does. A wedged substrate can hang these routes, and only these: every other route never
    touches the adapter.
    """
    if step_run_id is None:
        return None
    runtime = (
        await session.execute(
            select(Runtime)
            .join(StepRun, StepRun.runtime_id == Runtime.id)
            .where(StepRun.id == step_run_id)
        )
    ).scalar_one_or_none()
    if runtime is None:
        return None
    try:
        return _runtime_adapters().for_runtime(runtime, await spawned_kind(session, step_run_id))
    except (RuntimeRefused, AdapterUnavailable) as exc:
        log.warning("no adapter reads run %s's logs: %s", step_run_id, exc)
        return None


RuntimeAdapterDep = Annotated[RuntimeAdapter | None, Depends(runtime_adapter_dependency)]


#: `(config home) -> a started login child`. The child runs with `CODEX_HOME=<home>`, so the
#: login it completes lands as `<home>/auth.json` and nowhere near the operator's own `~/.codex`.
LoginRunner = Callable[[Path], Awaitable[LoginChild]]


def login_runner_dependency(settings: SettingsDep) -> LoginRunner:
    """The seam the login route starts a CLI through — the only reason it is a dependency is so
    tests can hand in a fake that never spawns anything."""
    return partial(start_device_login, settings.runtime.codex_cli.codex_bin)


LoginRunnerDep = Annotated[LoginRunner, Depends(login_runner_dependency)]


async def probe_http_dependency() -> AsyncIterator[httpx.AsyncClient]:
    """The client `test-credential` calls a vendor through, so a test answers with a mock."""
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS) as client:
        yield client


ProbeHttpDep = Annotated[httpx.AsyncClient, Depends(probe_http_dependency)]


#: `(connection) -> a client for it`: the seam saving a GitHub connection looks the App up
#: through, so a test answers with a client that reaches no GitHub.
ConnectionClientFactory = Callable[[GitHubConnection], GitHubClient]


def app_owner_dependency(settings: SettingsDep) -> AppOwner | None:
    """None when the deployment has no GitHub App."""
    return deployment_app_owner(settings.github_app)


AppOwnerDep = Annotated[AppOwner | None, Depends(app_owner_dependency)]


def connection_client_dependency() -> ConnectionClientFactory:
    return GitHubClient


ConnectionClientDep = Annotated[ConnectionClientFactory, Depends(connection_client_dependency)]
