"""A project's own `app` connection that holds the deployment's App, whose key reaches every
customer's installation, acts on the App owner's account alone."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from githubkit.exception import RequestError, RequestFailed
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.deps import access_reader_for, connection_client_dependency
from orchestrator.api.readiness import access_item
from orchestrator.forge.host import github_host
from orchestrator.github import app_owner as owner_mod
from orchestrator.github.app_owner import DeploymentAppOwner, deployment_app_owner
from orchestrator.github.client import GitHubClient
from orchestrator.github.connection import (
    PRIVATE_KEY_SECRET,
    GitHubConnection,
    names_deployment_app,
)
from orchestrator.github.errors import AppCredentialError, AppNotInstalled, NotTheAppOwners
from orchestrator.secrets import store
from orchestrator.settings import GitHubAppSettings
from tests.api_harness import build_app, client_for, make_settings, seed_project
from tests.test_github_factorial_mode import APP, KEY, RUN, _client, deployment, pem

__all__ = ["deployment", "pem"]

pytestmark = pytest.mark.usefixtures("deployment")

IDS = ["12", " 12 ", "0012", "Iv1.abc", "IV1.ABC", "12abc", "\uff11\uff12", "12.0"]


class Forge:
    """`GET /app` and the installation lookup; anything else is the mint's fake."""

    def __init__(self, mints: Callable[[httpx.Request], httpx.Response]) -> None:
        self.mints = mints
        self.paths: list[str] = []
        self.app: Any = {"id": 12, "owner": {"login": "Acme"}}
        self.status = 200
        self.lookup = "acme"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)
        if path.endswith("/app"):
            return httpx.Response(self.status, json=self.app)
        if path.endswith("/installation"):
            return httpx.Response(200, json=_installation(7, self.lookup))
        return self.mints(request)


def _installation(number: int, login: str) -> dict[str, Any]:
    from githubkit_schemas.latest.models import Installation, SimpleUser

    def body(model: Any) -> dict[str, Any]:
        return {
            field.alias or name: "x"
            for name, field in model.model_fields.items()
            if field.is_required()
        }

    return body(Installation) | {
        "id": number,
        "account": body(SimpleUser) | {"id": 1, "login": login, "site_admin": False},
        "app_id": 12,
        "target_id": 1,
        "repository_selection": "all",
        "permissions": {},
        "events": [],
        "single_file_name": None,
        "suspended_by": None,
        "suspended_at": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }


def _copy(pem: str, app_id: str = "12", **changed: Any) -> tuple[GitHubClient, Forge]:
    changed.setdefault("installations", {"acme": 7, "victim": 9})
    client, mints = _client(pem, {}, mode="app", app_id=app_id, **changed)
    forge = Forge(mints)
    client._transport = httpx.MockTransport(forge)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    return client, forge


def _calls(client: GitHubClient, repo: str) -> list[Callable[[], Any]]:
    return [
        lambda: client.api(repo),
        lambda: client.mint_run_token(repo, RUN),
        lambda: client.mint_read_token([repo]),
        lambda: client.installation_access(repo),
        lambda: client.installation_for(repo),
    ]


@pytest.mark.parametrize("app_id", IDS)
@pytest.mark.parametrize("installations", [{"acme": 7, "victim": 9}, {}], ids=["stored", "none"])
async def test_a_copied_key_reaches_no_customer_s_repository(
    pem: str, app_id: str, installations: dict[str, int]
) -> None:
    client, forge = _copy(pem, app_id, installations=installations)
    for call in _calls(client, "victim/private"):
        with pytest.raises(NotTheAppOwners, match="Choose the Factorial GitHub App"):
            await call()
    # The App's owner, asked once, and nothing after it.
    assert forge.paths == ["/app"]


async def test_the_app_owner_s_own_repositories_are_reached_as_before(pem: str) -> None:
    client, forge = _copy(pem)
    await client.api("ACME/anything")
    await client.mint_run_token("acme/anything", RUN)
    await client.mint_read_token(["acme/anything"])
    lookup = "/repos/ACME/anything/installation"
    assert forge.paths == ["/app", lookup] + ["/app/installations/7/access_tokens"] * 3
    with pytest.raises(NotTheAppOwners):
        await client.api("victim/private")


async def test_a_moved_repository_s_old_name_reaches_no_one_else(pem: str) -> None:
    client, forge = _copy(pem, installations={})
    forge.lookup = "victim"
    with pytest.raises(NotTheAppOwners):
        await client.api("acme/moved")
    assert not any(path.endswith("access_tokens") for path in forge.paths)
    forge.lookup = "Acme"
    assert await client.installation_for("acme/own") == 7


async def test_a_stored_installation_is_never_trusted_for_a_copied_key(pem: str) -> None:
    """One saved through a moved repository's redirect is a customer's under the owner's name."""
    client, forge = _copy(pem, installations={"acme": 9})
    await client.mint_run_token("acme/own", RUN)
    await client.api("acme/other")
    assert not any("/installations/9/" in path for path in forge.paths)
    assert [path for path in forge.paths if path.endswith("/installation")] == [
        "/repos/acme/own/installation"
    ]
    client, forge = _copy(pem, installations={"acme": 7})
    forge.lookup = "victim"
    for call in _calls(client, "acme/moved"):
        with pytest.raises(NotTheAppOwners):
            await call()
    assert not any(path.endswith("access_tokens") for path in forge.paths)


@pytest.mark.parametrize(
    "app",
    [
        {},
        {"id": 12},
        {"id": 12, "owner": None},
        {"id": 12, "owner": {"slug": "enterprise"}},
        {"owner": {"login": "victim"}},
        {"id": True, "owner": {"login": "victim"}},
        [],
    ],
)
async def test_an_owner_github_does_not_name_is_refused(pem: str, app: Any) -> None:
    client, forge = _copy(pem)
    forge.app = app
    with pytest.raises(AppCredentialError):
        await client.mint_run_token("victim/private", RUN)
    assert forge.paths == ["/app"]


@pytest.mark.parametrize("status", [401, 404])
async def test_a_refused_key_is_permanent(pem: str, status: int) -> None:
    client, forge = _copy(pem)
    forge.status = status
    with pytest.raises(AppCredentialError):
        await client.api("acme/own")
    assert set(forge.paths) == {"/app"}


async def test_an_owner_that_cannot_be_read_now_is_tried_again(
    pem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, forge = _copy(pem)
    forge.status = 403
    with pytest.raises(RequestFailed):
        await client.api("acme/own")

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no")

    client._transport = httpx.MockTransport(down)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    with pytest.raises(RequestError) as raised:
        await client.api("acme/own")
    assert not isinstance(raised.value, RequestFailed)
    forge.status = 200
    client._transport = httpx.MockTransport(forge)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    await client.api("acme/own")


async def test_another_app_needs_no_owner(pem: str) -> None:
    """An App an enterprise owns names no login, and is not ours to refuse."""
    client, forge = _copy(pem, "Iv1.other")
    forge.app = {"id": 99, "owner": {"slug": "enterprise"}}
    await client.api("victim/private")
    assert forge.paths == ["/app", "/app/installations/9/access_tokens"]


async def test_the_deployment_s_app_with_no_owner_login_says_so(pem: str) -> None:
    client, forge = _copy(pem)
    forge.app = {"id": 12, "owner": {"slug": "enterprise"}}
    with pytest.raises(AppCredentialError, match="does not name the account"):
        await client.api("acme/own")


async def test_a_dropped_connection_is_tried_again_before_anything_is_held(pem: str) -> None:
    client, forge = _copy(pem, "Iv1.other")
    forge.app = {"id": 99, "owner": {"login": "someone"}}
    drops = 1
    asked = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal drops, asked
        asked += request.url.path == "/app"
        if drops:
            drops -= 1
            raise httpx.ConnectError("dropped")
        return forge(request)

    client._transport = httpx.MockTransport(flaky)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    await client.api("victim/private")
    assert asked == 2
    other, forge = _copy(pem, "Iv1.other")
    forge.app = {"id": 99, "owner": {"login": "someone"}}
    drops, asked = 2, 0
    other._transport = httpx.MockTransport(flaky)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    with pytest.raises(RequestError):
        await other.api("victim/private")
    assert asked == 2
    await other.api("victim/private")


@pytest.mark.parametrize("app_id", ["13", "120"])
async def test_every_other_app_is_unchanged(pem: str, app_id: str) -> None:
    client, forge = _copy(pem, app_id)
    await client.api("victim/private")
    assert forge.paths == ["/app/installations/9/access_tokens"]


@pytest.mark.parametrize("app_id", ["odd", "Iv1.other", "Iv23liOther"])
async def test_an_id_that_is_no_number_is_github_s_to_read(pem: str, app_id: str) -> None:
    """A client ID's shape is no proof of whose it is."""
    client, _ = _copy(pem, app_id)
    with pytest.raises(NotTheAppOwners):
        await client.api("victim/private")
    client, forge = _copy(pem, app_id)
    forge.app = {"id": 99, "owner": {"login": "someone"}}
    await client.api("victim/private")
    assert forge.paths[-1] == "/app/installations/9/access_tokens"


async def test_an_enterprise_server_s_app_is_unchanged(pem: str) -> None:
    host = github_host({"github": {"base_url": "https://ghe.corp.example"}})
    client, forge = _copy(pem, host=host)
    await client.mint_run_token("victim/private", RUN)
    assert not any(path.endswith("/app") for path in forge.paths)


@pytest.mark.parametrize("name", ["api.github.com", "github.com.", "api.github.com."])
async def test_another_spelling_of_github_com_is_no_way_round(pem: str, name: str) -> None:
    host = github_host({"github": {"base_url": f"https://{name}"}})
    client, forge = _copy(pem, host=host)
    with pytest.raises(NotTheAppOwners):
        await client.mint_run_token("victim/private", RUN)
    assert len(forge.paths) == 1


async def test_unset_settings_change_nothing(
    pem: str, deployment: Callable[..., None]
) -> None:
    deployment(GitHubAppSettings())
    client, forge = _copy(pem)
    await client.api("victim/private")
    assert forge.paths == ["/app/installations/9/access_tokens"]
    assert not names_deployment_app("", GitHubAppSettings())


async def test_readiness_says_what_to_choose(pem: str) -> None:
    client, _ = _copy(pem)
    row = await access_item(access_reader_for(client, ["victim/private"]))
    assert row.state == "blocked" and row.detail is not None
    assert "Choose the Factorial GitHub App on Git source." in row.detail
    assert "Install it there" not in row.detail
    assert issubclass(NotTheAppOwners, AppNotInstalled)


# --- the deployment's own reading, for the webhook ---------------------------------------------


async def test_the_owner_is_read_once_with_the_deployment_s_key(
    pem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, mints = _client(pem, {})
    forge = Forge(mints)
    client._transport = httpx.MockTransport(forge)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    now = 1000.0
    monkeypatch.setattr(owner_mod.time, "monotonic", lambda: now)
    owner = DeploymentAppOwner(client)
    forge.app, named = {"id": 12, "owner": {"slug": "enterprise"}}, forge.app
    assert await DeploymentAppOwner(client).read() is None
    client, mints = _client(pem, {})
    client._transport = httpx.MockTransport(forge)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    owner = DeploymentAppOwner(client)
    forge.app = named
    forge.paths.clear()
    forge.status = 403
    assert owner.known is None and await owner.read() is None and await owner.read() is None
    assert len(forge.paths) == 1
    forge.status, now = 200, now + owner_mod.RETRY_SECONDS
    assert await owner.read() == "acme" and await owner.read() == "acme"
    assert owner.known == "acme" and len(forge.paths) == 2
    assert deployment_app_owner(GitHubAppSettings()) is None
    assert deployment_app_owner(APP) is deployment_app_owner(APP)


# --- the save ----------------------------------------------------------------------------------


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("app_id", ["12", "Iv1.abc"])
async def test_saving_with_the_stored_key_is_refused_for_a_customer_s_repository(
    auth: dict[str, str], async_session: AsyncSession, pem: str, app_id: str
) -> None:
    project = await seed_project(async_session, "acme/own")
    bag = {"mode": "app", "app_id": app_id, "installations": {"acme": 7}}
    project.settings = {"github": bag}
    await async_session.flush()
    await store.put(async_session, project.id, PRIVATE_KEY_SECRET, pem)
    forges: list[Forge] = []

    def make(connection: GitHubConnection) -> GitHubClient:
        assert connection.private_key == SecretStr(pem)
        client, forge = _copy(pem, connection.app_id, installations={})

        async def describe_app() -> str:
            return "run-factorial[bot]"

        client.describe_app = describe_app
        forges.append(forge)
        return client

    app = build_app(make_settings(), async_session)
    app.dependency_overrides[connection_client_dependency] = lambda: make
    url = f"/api/projects/{project.id}"
    async with client_for(app) as client:
        moved = await client.patch(url, headers=auth, json={"github_repo": "victim/private"})
        assert moved.status_code == 200, moved.text
        saved = await client.put(
            f"{url}/github-connection", headers=auth, json={"mode": "app"}
        )
    assert saved.status_code == 422, saved.text
    assert "Choose the Factorial GitHub App on Git source." in saved.json()["detail"]
    assert KEY not in saved.text
    assert not any(path.endswith("/installation") for path in forges[0].paths)
    await async_session.refresh(project)
    assert project.settings["github"] == bag
