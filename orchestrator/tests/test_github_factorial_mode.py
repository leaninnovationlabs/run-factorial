"""Mode `factorial`: one deployment-wide App key, which reaches every installation of the App, may
act only on the repositories a project proved. The mints run githubkit's real request path, against
a transport that answers as GitHub does."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from githubkit.exception import RequestFailed
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.deps import ApiGitHub, access_reader_for, github_for_dependency
from orchestrator.api.readiness import access_item, core_items, github_standing
from orchestrator.api.services.github_connection import connection_out
from orchestrator.api.services.refs import ticket_source
from orchestrator.db.models import Project, TicketSource, TicketSourceKind
from orchestrator.github import connection as mod
from orchestrator.github import pool as pool_mod
from orchestrator.github.client import GitHubClient
from orchestrator.github.connection import (
    TOKEN_SECRET,
    WEBHOOK_SECRET,
    GitHubConnection,
    connection_for_project,
    has_connection,
    project_bot_login,
)
from orchestrator.github.errors import AppCredentialError, RepositoryNotProven
from orchestrator.github.pool import GitHubPool
from orchestrator.github.scopes import APP_PERMISSIONS, READ_PERMISSIONS
from orchestrator.secrets import store
from orchestrator.settings import GitHubAppSettings, RuntimeSettings, Settings
from tests.api_harness import build_app, client_for, make_settings, seed_project

KEY = "-----BEGIN PRIVATE KEY-----\nc2VjcmV0\n-----END PRIVATE KEY-----"
APP = GitHubAppSettings(
    app_id="12",
    slug="run-factorial",
    private_key=SecretStr(KEY),
    webhook_secret=SecretStr("whsec-shared"),
    client_id="Iv1.abc",
    client_secret=SecretStr("client-shared"),
)
RUN = {"contents": "write"}


@pytest.mark.parametrize("app_id", ["012", "0", "12a", "١٢"])
def test_an_app_id_is_the_number_github_writes(app_id: str) -> None:
    """GitHub never writes a leading zero, and the webhook route compares IDs as text."""
    with pytest.raises(ValueError, match="App's number"):
        APP.model_validate({**APP.model_dump(), "app_id": app_id})


def _settings(app: GitHubAppSettings = APP, *, master_key: str = "a2V5") -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        github_app=app,
        master_key=SecretStr(master_key),
        runtime=RuntimeSettings(offered=["claude_api@e2b"]),
    )


@pytest.fixture
def deployment(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def use(app: GitHubAppSettings = APP, *, master_key: str = "a2V5") -> None:
        settings = _settings(app, master_key=master_key)
        monkeypatch.setattr(mod, "get_settings", lambda: settings)

    use()
    return use


def _bag(**changed: Any) -> dict[str, Any]:
    return {
        "mode": "factorial",
        "bot_login": "an-old-name[bot]",
        "installations": {"Acme": 7},
        "repositories": {"Acme/Widgets": 101},
        "code_repository": "Acme/Widgets",
        "intake_repository": None,
        "confirmed_by": "octocat",
        **changed,
    }


# --- the connection -------------------------------------------------------------------------


@pytest.fixture
def repos(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the project's GitHub work reaches; the store refuses every read."""
    found = ["acme/widgets"]

    async def github_repos(_session: object, _project: Project) -> list[str]:
        return found

    async def refuse(*_: object) -> Any:
        raise AssertionError("mode factorial reads no project secret")

    monkeypatch.setattr(mod, "github_repos", github_repos)
    monkeypatch.setattr(mod.store, "get_many", refuse)
    monkeypatch.setattr(mod.store, "list_names", refuse)
    return found


def _project(**changed: Any) -> Project:
    return Project(id=1, github_repo="acme/widgets", settings={"github": _bag(**changed)})


async def _resolved(project: Project) -> GitHubConnection | None:
    return await connection_for_project(None, project, with_webhook_secret=True)  # type: ignore[arg-type]


@pytest.mark.usefixtures("deployment")
async def test_the_connection_is_the_deployment_s_app_over_the_proved_repositories(
    repos: list[str],
) -> None:
    connection = await _resolved(_project())
    assert connection is not None
    assert connection.mode == "factorial" and connection.app_id == "12"
    assert connection.private_key is not None
    assert connection.private_key.get_secret_value() == KEY
    assert dict(connection.repositories) == {"acme/widgets": 101}
    assert connection.code_repository == "acme/widgets"
    assert connection.token is None
    # A delivery at the project's own URL must verify against nothing of the deployment's.
    assert connection.webhook_secret is None
    for secret in ("c2VjcmV0", "whsec-shared", "client-shared"):
        assert secret not in repr(connection)


async def test_the_mode_does_not_exist_without_the_settings(
    deployment: Callable[..., None], repos: list[str]
) -> None:
    deployment(GitHubAppSettings())
    assert await _resolved(_project()) is None
    assert await has_connection(None, _project()) is False  # type: ignore[arg-type]
    assert project_bot_login(_project()) == ""


@pytest.mark.usefixtures("deployment")
@pytest.mark.parametrize(
    "changed",
    [
        {"repositories": {}},
        {"repositories": {"acme/other": 5}},
        {"repositories": {"acme/widgets": "101"}},
        {"repositories": {"acme/widgets": True}},
        {"repositories": ["acme/widgets"]},
        {"code_repository": None},
        {"code_repository": "acme/other", "repositories": {"acme/widgets": 1, "acme/other": 2}},
        {"code_repository": None, "intake_repository": "acme/widgets"},
        {"installations": {}},
        {"installations": {"other": 7}},
        {"base_url": "https://ghe.example.com"},
        {"ca_bundle": "-----BEGIN CERTIFICATE-----"},
    ],
)
async def test_an_unproved_or_off_host_project_has_no_connection(
    repos: list[str], changed: dict[str, Any]
) -> None:
    assert await _resolved(_project(**changed)) is None
    assert await has_connection(None, _project(**changed)) is False  # type: ignore[arg-type]


@pytest.mark.usefixtures("deployment")
async def test_an_unproved_intake_repository_holds_the_whole_project(repos: list[str]) -> None:
    repos.append("victim/private")
    assert await _resolved(_project()) is None
    assert await has_connection(None, _project()) is False  # type: ignore[arg-type]


_TWO = {
    "installations": {"acme": 7, "other": 9},
    "repositories": {"acme/widgets": 101, "other/issues": 202},
}


@pytest.mark.usefixtures("deployment")
@pytest.mark.parametrize(
    ("code", "intake", "reached", "held"),
    [
        pytest.param("acme/widgets", "other/issues", ["acme/widgets", "Other/Issues"], False),
        pytest.param("acme/widgets", "other/issues", ["acme/widgets"], False, id="back to code"),
        pytest.param("acme/widgets", "other/issues", ["other/issues"], True, id="promoted"),
        pytest.param(
            "acme/widgets", "other/issues", ["other/issues", "acme/widgets"], True, id="swapped"
        ),
        pytest.param(
            "acme/widgets", None, ["acme/widgets", "other/issues"], True, id="not chosen as intake"
        ),
    ],
)
async def test_each_repository_keeps_the_role_it_was_chosen_for(
    repos: list[str], code: str, intake: str | None, reached: list[str], held: bool
) -> None:
    repos[:] = reached
    project = _project(**_TWO, code_repository=code, intake_repository=intake)
    connection = await _resolved(project)
    assert (connection is None) == held
    assert await has_connection(None, project) is not held  # type: ignore[arg-type]
    if connection is not None:
        # No more than the project reaches now.
        assert set(connection.repositories) == {repo.lower() for repo in reached}
        assert set(connection.installations) == {repo.split("/")[0].lower() for repo in reached}


async def test_the_bot_login_follows_the_slug_and_not_the_stored_copy(
    deployment: Callable[..., None],
) -> None:
    assert project_bot_login(_project()) == "run-factorial[bot]"
    deployment(APP.model_copy(update={"slug": "renamed"}))
    assert project_bot_login(_project()) == "renamed[bot]"
    assert project_bot_login(_project(mode="app")) == "an-old-name[bot]"


async def test_has_connection_needs_no_secret_where_the_process_holds_none(
    deployment: Callable[..., None], repos: list[str]
) -> None:
    deployment(GitHubAppSettings(), master_key="")
    assert await has_connection(None, _project()) is True  # type: ignore[arg-type]
    assert await has_connection(None, _project(repositories={})) is False  # type: ignore[arg-type]
    # The stored proof alone never resolves a credential.
    assert await _resolved(_project()) is None


# --- clients are kept apart -----------------------------------------------------------------


def _connection(
    repositories: dict[str, int] | None = None, **changed: Any
) -> GitHubConnection:
    fields: dict[str, Any] = {
        "mode": "factorial",
        "app_id": "12",
        "private_key": SecretStr(KEY),
        "token": None,
        "webhook_secret": None,
        "bot_login": "run-factorial[bot]",
        "installations": {"Acme": 7},
        "repositories": {"acme/widgets": 101} if repositories is None else repositories,
        "code_repository": "acme/widgets",
    }
    return GitHubConnection(**{**fields, **changed})


async def test_two_projects_on_one_installation_share_no_client_or_contents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connections = {
        1: _connection({"acme/widgets": 101}),
        2: _connection({"acme/gadgets": 202}),
        3: _connection({"acme/widgets": 303}),
        4: _connection({"acme/widgets": 101}, mode="app"),
        # The same repositories with the roles swapped.
        5: _connection({"acme/widgets": 101, "acme/gadgets": 202}),
        6: _connection(
            {"acme/widgets": 101, "acme/gadgets": 202}, code_repository="acme/gadgets"
        ),
    }

    async def resolve(_session: object, project: Project) -> GitHubConnection:
        return connections[project.id]

    monkeypatch.setattr(pool_mod, "connection_for_project", resolve)
    pool = GitHubPool()
    clients = [await pool.for_project(None, Project(id=n)) for n in connections]  # type: ignore[arg-type]
    assert len({id(client) for client in clients}) == 6
    assert len({id(pool.contents(c)) for c in clients if c is not None}) == 6


def test_only_this_mode_s_fingerprint_reads_the_repositories() -> None:
    app = _connection({}, mode="app")
    assert app.fingerprint == _connection({"acme/widgets": 1}, mode="app").fingerprint


# --- the mints ------------------------------------------------------------------------------


_NULLS = {"license", "description", "mirror_url", "homepage", "language", "owner"}
_INTS = {"forks", "forks_count", "stargazers_count", "watchers_count", "size", "open_issues_count"}
_INTS |= {"open_issues", "watchers"}


def _repository(repo_id: int, full_name: str) -> dict[str, Any]:
    from githubkit_schemas.latest.models import Repository

    body: dict[str, Any] = {}
    for name, field in Repository.model_fields.items():
        alias = field.alias or name
        if field.is_required():
            body[alias] = 0 if name in _INTS else "x"
        if alias in _NULLS or name.endswith("_at"):
            body[alias] = None
    body |= {"fork": False, "has_pages": False, "disabled": False}
    return body | {"id": repo_id, "full_name": full_name, "name": full_name.split("/")[1]}


class GitHub:
    """Answers the mint and records every request. `held` is what the token covers; None echoes
    the request's IDs under the names `names` gives them, and `status` refuses the mint."""

    def __init__(self, names: dict[int, str]) -> None:
        self.names = names
        self.held: list[dict[str, Any]] | None = None
        self.leave_out_repositories = False
        self.status = 201
        self.message = "no"
        self.installation_status: int | None = None
        self.paths: list[str] = []
        self.mints: list[dict[str, Any]] = []
        self.jwts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if self.installation_status is not None and request.method == "GET":
            return httpx.Response(self.installation_status, json={"message": "Not Found"})
        assert request.url.path.endswith("/access_tokens"), request.url.path
        self.jwts.append(request.headers["authorization"])
        body = json.loads(request.content)
        self.mints.append(body)
        if self.status != 201:
            return httpx.Response(self.status, json={"message": self.message})
        held = self.held
        if held is None:
            held = [_repository(n, self.names[n]) for n in body.get("repository_ids", [])]
        reply = {
            "token": f"ghs_{len(self.mints)}",
            "expires_at": "2099-01-01T00:00:00Z",
            "permissions": body["permissions"],
        }
        if not self.leave_out_repositories:
            reply["repositories"] = held
        return httpx.Response(201, json=reply)


@pytest.fixture(scope="module")
def pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )


def _client(
    pem: str, repositories: dict[str, int] | None = None, **changed: Any
) -> tuple[GitHubClient, GitHub]:
    connection = _connection(repositories, private_key=SecretStr(pem), **changed)
    client = GitHubClient(connection)
    github = GitHub({n: name for name, n in connection.repositories.items()})
    client._transport = httpx.MockTransport(github)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    return client, github


async def test_every_mint_is_scoped_to_the_proved_ids(pem: str) -> None:
    client, github = _client(pem, {"acme/widgets": 101, "acme/intake": 102})

    await client.api("Acme/Widgets")
    run = await client.mint_run_token("Acme/Widgets", RUN)
    read = await client.mint_read_token(["acme/widgets", "acme/intake"])

    assert github.mints == [
        {"repository_ids": [101, 102], "permissions": dict(APP_PERMISSIONS)},
        {"repository_ids": [101], "permissions": RUN},
        {"repository_ids": [101, 102], "permissions": dict(READ_PERMISSIONS)},
    ]
    assert run.repo == "Acme/Widgets" and read.repos == ("acme/widgets", "acme/intake")
    assert all("workflows" not in mint["permissions"] for mint in github.mints)


async def test_the_orchestrator_s_token_covers_its_own_installation_alone(pem: str) -> None:
    client, github = _client(
        pem,
        {"acme/widgets": 101, "other/intake": 202},
        installations={"acme": 7, "other": 9},
    )
    await client.api("acme/widgets")
    await client.api("other/intake")
    assert [mint["repository_ids"] for mint in github.mints] == [[101], [202]]
    assert [path.split("/")[-2] for path in github.paths] == ["7", "9"]


async def test_an_unproved_repository_is_refused_before_github_is_called(pem: str) -> None:
    client, github = _client(pem)

    # On the same installation as a proved one, and on another owner altogether.
    for repo in ("acme/secret", "victim/private"):
        with pytest.raises(RepositoryNotProven):
            await client.api(repo)
        with pytest.raises(RepositoryNotProven):
            await client.mint_run_token(repo, RUN)
        with pytest.raises(RepositoryNotProven):
            await client.mint_read_token([repo])
        with pytest.raises(RepositoryNotProven):
            await client.installation_for(repo)
        with pytest.raises(RepositoryNotProven):
            await client.installation_access(repo)
    with pytest.raises(RepositoryNotProven):
        await client.mint_read_token(["acme/widgets", "acme/secret"])
    assert github.paths == []


async def test_a_run_never_gets_a_token_on_the_intake_repository(pem: str) -> None:
    """A process can name it as its `workspace.repo`; it was chosen as the ticket source, not
    to be written to."""
    client, github = _client(pem, {"acme/widgets": 101, "acme/issues": 102})
    with pytest.raises(RepositoryNotProven, match="not this project's code repository"):
        await client.mint_run_token("Acme/Issues", RUN)
    assert github.paths == []
    await client.mint_run_token("Acme/Widgets", RUN)
    await client.mint_read_token(["acme/issues"])
    await client.api("acme/issues")


async def test_a_cached_token_never_answers_for_an_unproved_repository(pem: str) -> None:
    client, github = _client(pem)
    await client.api("acme/widgets")
    with pytest.raises(RepositoryNotProven):
        await client.api("acme/secret")
    assert len(github.mints) == 1


async def test_an_installation_is_never_looked_up(pem: str) -> None:
    client, github = _client(pem, installations={})
    for call in (
        client.installation_for("acme/widgets"),
        client.api("acme/widgets"),
        client.mint_run_token("acme/widgets", RUN),
    ):
        with pytest.raises(RepositoryNotProven, match="no installation on acme"):
            await call
    assert github.paths == []


async def test_a_token_with_no_proved_repository_is_never_minted(pem: str) -> None:
    """GitHub reads an empty list as every repository of the installation."""
    client, github = _client(pem)
    with pytest.raises(RepositoryNotProven):
        await client._installation_token(8)  # pyright: ignore[reportPrivateUsage]
    assert github.paths == []


@pytest.mark.parametrize(
    "held",
    [
        pytest.param([(101, "acme/renamed")], id="renamed"),
        pytest.param([(999, "acme/widgets")], id="recreated"),
        pytest.param([(101, "other/widgets")], id="transferred"),
        pytest.param([(101, "acme/widgets"), (102, "acme/more")], id="wider"),
        pytest.param([], id="none"),
        pytest.param(None, id="not named"),
    ],
)
async def test_a_token_over_anything_but_the_proved_repository_is_refused(
    pem: str, held: list[tuple[int, str]] | None
) -> None:
    client, github = _client(pem)
    github.leave_out_repositories = held is None
    github.held = [_repository(*repo) for repo in held or []]
    for mint in (
        lambda: client.api("acme/widgets"),
        lambda: client.mint_run_token("acme/widgets", RUN),
        lambda: client.mint_read_token(["acme/widgets"]),
    ):
        with pytest.raises(RepositoryNotProven, match="Choose the repository again on Git source"):
            await mint()
    # Nothing refused was kept: the next call mints again.
    assert len(github.mints) == 3


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (404, "Not Found"),
        (
            422,
            "There is at least one repository that does not exist or is not accessible to the "
            "parent installation.",
        ),
    ],
)
async def test_a_removed_installation_or_a_repository_it_lost_is_held(
    pem: str, status: int, message: str
) -> None:
    client, github = _client(pem)
    github.status, github.message = status, message
    with pytest.raises(RepositoryNotProven, match="Choose the repository again"):
        await client.mint_run_token("acme/widgets", RUN)


async def test_a_suspended_installation_is_held_and_named(pem: str) -> None:
    client, github = _client(pem)
    github.status, github.message = 403, "This installation has been suspended"
    with pytest.raises(RepositoryNotProven, match="App is suspended"):
        await client.mint_run_token("acme/widgets", RUN)


async def test_a_403_that_is_not_a_suspension_is_left_as_github_raised_it(pem: str) -> None:
    client, github = _client(pem)
    github.status, github.message = 403, "API rate limit exceeded for installation"
    with pytest.raises(Exception) as raised:
        await client.mint_run_token("acme/widgets", RUN)
    assert not isinstance(raised.value, AppCredentialError)


@pytest.mark.parametrize(
    "message",
    ["The permissions requested are not granted to this installation.", "Validation Failed"],
)
async def test_a_refusal_that_is_not_the_repository_s_never_blames_the_proof(
    pem: str, message: str
) -> None:
    client, github = _client(pem)
    github.status, github.message = 422, message
    with pytest.raises(AppCredentialError) as raised:
        await client.mint_run_token("acme/widgets", RUN)
    assert not isinstance(raised.value, RepositoryNotProven)
    assert message.rstrip(".") in str(raised.value)
    assert "Choose the repository" not in str(raised.value)
    assert ("owner of the account must accept" in str(raised.value)) == ("permission" in message)


async def test_readiness_names_a_removed_installation(pem: str) -> None:
    client, github = _client(pem)
    github.installation_status = 404
    row = await access_item(access_reader_for(client, ["acme/widgets"]))
    assert row.state == "blocked"
    assert row.detail is not None and "no longer installed" in row.detail
    assert row.detail.endswith("Choose the repository again on Git source.")


async def test_an_app_project_s_installation_read_keeps_its_answer(pem: str) -> None:
    client, github = _client(pem, {}, mode="app", installations={"acme": 7})
    github.installation_status = 404
    with pytest.raises(RequestFailed):
        await client.installation_access("acme/widgets")


async def test_a_refused_key_names_the_deployment_not_the_project(pem: str) -> None:
    client, github = _client(pem)
    github.status = 401
    with pytest.raises(AppCredentialError, match="deployment's GitHub App key"):
        await client.mint_run_token("acme/widgets", RUN)
    broken, unreached = _client(KEY)
    with pytest.raises(AppCredentialError, match="deployment's GitHub App private key") as raised:
        await broken.mint_run_token("acme/widgets", RUN)
    assert "c2VjcmV0" not in str(raised.value)
    assert unreached.paths == []


@pytest.mark.parametrize("mode", ["app", "factorial"])
async def test_naming_an_app_s_id_with_another_key_never_signs_as_that_app(
    pem: str, mode: str
) -> None:
    """githubkit keeps a signed JWT in a cache one per process, keyed by App ID: an App project
    that named the deployment App's public ID, with any key, reached every installation of it."""
    client, _ = _client(pem)
    await client.mint_run_token("acme/widgets", RUN)
    thief, github = _client(KEY, mode=mode)
    with pytest.raises(AppCredentialError):
        await thief.mint_run_token("acme/widgets", RUN)
    assert github.jwts == []


async def test_an_app_connection_still_mints_by_name_and_looks_up(pem: str) -> None:
    client, github = _client(pem, {}, mode="app", installations={"acme": 7})
    await client.api("acme/anything")
    await client.mint_run_token("acme/anything", RUN)
    assert github.mints == [
        {"permissions": dict(APP_PERMISSIONS)},
        {"repositories": ["anything"], "permissions": RUN},
    ]


# --- readiness ------------------------------------------------------------------------------


async def test_readiness_names_a_repository_that_must_be_chosen_again(pem: str) -> None:
    client, _ = _client(pem)
    row = await access_item(access_reader_for(client, ["acme/unproved"]))
    assert row.state == "blocked"
    assert row.detail is not None and row.detail.endswith(
        "Choose the repository again on Git source."
    )


@pytest.mark.usefixtures("deployment")
async def test_the_connection_row_says_to_choose_the_repository_again(repos: list[str]) -> None:
    repos.append("victim/private")
    standing = await github_standing(None, _project(), None)  # type: ignore[arg-type]
    rows = {row.key: row for row in core_items(None, [], [], None, standing)}
    assert rows["github_connection"].state == "blocked"
    assert rows["github_connection"].detail == "Choose the repository again on Git source."


async def test_the_connection_row_names_a_deployment_with_no_app(
    deployment: Callable[..., None], repos: list[str]
) -> None:
    """An operator's fix: choosing the repository again changes nothing."""
    deployment(GitHubAppSettings())
    standing = await github_standing(None, _project(), None)  # type: ignore[arg-type]
    rows = {row.key: row for row in core_items(None, [], [], None, standing)}
    assert rows["github_connection"].state == "blocked"
    detail = rows["github_connection"].detail
    assert detail is not None and "Factorial GitHub App is not set up" in detail
    assert "Choose the repository" not in detail


# --- through the routes and the database ------------------------------------------------------

database = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("master_key", "deployment"),
    pytest.mark.asyncio(loop_scope="session"),
]


async def _seed(session: AsyncSession) -> Project:
    project = await seed_project(session)
    project.settings = {
        "github": _bag(
            installations={"acme": 7},
            repositories={project.github_repo: 101},
            code_repository=project.github_repo,
        )
    }
    session.add(
        TicketSource(
            project_id=project.id,
            kind=TicketSourceKind.GITHUB,
            external_ref=project.github_repo,
        )
    )
    await session.flush()
    return project


class TestRoutes:
    pytestmark = database

    async def test_naming_another_s_repository_leaves_the_project_without_a_connection(
        self, auth: dict[str, str], async_session: AsyncSession
    ) -> None:
        project = await _seed(async_session)
        assert await connection_for_project(async_session, project) is not None
        assert await has_connection(async_session, project) is True
        async with client_for(build_app(make_settings(), async_session)) as client:
            source = await client.put(
                f"/api/projects/{project.id}/ticket-source",
                headers=auth,
                json={"kind": "github", "external_ref": "victim/private"},
            )
            assert source.status_code == 200, source.text
            assert await connection_for_project(async_session, project) is None
            assert await has_connection(async_session, project) is False

    async def test_a_moved_project_repository_is_not_inherited(
        self, auth: dict[str, str], async_session: AsyncSession
    ) -> None:
        project = await _seed(async_session)
        async with client_for(build_app(make_settings(), async_session)) as client:
            moved = await client.patch(
                f"/api/projects/{project.id}", headers=auth, json={"github_repo": "victim/private"}
            )
            assert moved.status_code == 200, moved.text
        await async_session.refresh(project)
        assert await connection_for_project(async_session, project) is None

    async def test_no_body_can_write_the_proof(
        self, auth: dict[str, str], async_session: AsyncSession
    ) -> None:
        forged = _bag(installations={"victim": 9}, repositories={"victim/private": 9})
        project = await seed_project(async_session)
        async with client_for(build_app(make_settings(), async_session)) as client:
            patched = await client.patch(
                f"/api/projects/{project.id}",
                headers=auth,
                json={"github_repo": "victim/private", "settings": {"github": forged}},
            )
            assert patched.status_code == 200, patched.text
            saved = await client.put(
                f"/api/projects/{project.id}/github-connection", headers=auth, json=forged
            )
            assert saved.status_code == 422, saved.text
        await async_session.refresh(project)
        assert "github" not in (project.settings or {})
        assert await connection_for_project(async_session, project) is None

    async def test_neither_webhook_url_verifies_with_a_leftover_project_secret(
        self, async_session: AsyncSession
    ) -> None:
        project = await _seed(async_session)
        await store.put(async_session, project.id, WEBHOOK_SECRET, "left")
        await store.put(async_session, project.id, TOKEN_SECRET, "left")
        connection = await connection_for_project(
            async_session, project, with_webhook_secret=True
        )
        assert connection is not None
        assert connection.webhook_secret is None and connection.token is None
        async with client_for(build_app(make_settings(), async_session)) as client:
            refused = await client.post(
                f"/webhooks/github/projects/{project.id}", content=b"{}"
            )
            assert refused.status_code in (401, 404)
        source = await ticket_source(async_session, project.id)
        assert source is not None and source.webhook_verified_at is None

    async def test_the_connection_reads_back_with_no_secret(
        self, async_session: AsyncSession
    ) -> None:
        out = await connection_out(async_session, await _seed(async_session))
        assert out.mode == "factorial" and out.bot_login == "run-factorial[bot]"
        assert out.webhook_url == "" and out.app_id == ""
        for secret in ("c2VjcmV0", "whsec-shared", "client-shared"):
            assert secret not in out.model_dump_json()

    async def test_the_assistant_gets_a_scoped_token_the_bot_login_and_no_proxy(
        self, auth: dict[str, str], async_session: AsyncSession, pem: str
    ) -> None:
        project = await _seed(async_session)
        repo = project.github_repo
        client_, github = _client(pem, {repo: 101}, installations={"acme": 7})
        held = {"total_count": 1, "repositories": [_repository(101, repo)]}

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/installation/repositories":
                return httpx.Response(200, json=held)
            return github(request)

        client_._transport = httpx.MockTransport(answer)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]

        async def github_for(found: Project) -> ApiGitHub | None:
            if found.id != project.id:
                return None
            return ApiGitHub(client_, pool_mod.pool().contents(client_), "run-factorial[bot]")

        app = build_app(make_settings(), async_session)
        app.dependency_overrides[github_for_dependency] = lambda: github_for
        async with client_for(app) as client:
            response = await client.post("/api/orgs/default/assistant/github-token", headers=auth)
            assert response.status_code == 200, response.text
            [entry] = [e for e in response.json() if repo in e["repos"]]
            assert entry["repos"] == [repo] and entry["bot_login"] == "run-factorial[bot]"
            assert github.mints[-1]["repository_ids"] == [101]
            assert pem not in response.text
            proxied = await client.get(
                f"/api/assistant/github/projects/{project.id}/repos/{repo}", headers=auth
            )
            assert proxied.status_code == 404
