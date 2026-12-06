"""A project's GitLab token and CA are for the server they were given for: a settings write that
moves the project to another removes them before anything can send them there."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.api.deps import account_sessions_dependency, get_db_session
from orchestrator.db.models import Project, TicketSource, TicketSourceKind
from orchestrator.forge import hosts
from orchestrator.gitlab import project_client
from orchestrator.gitlab.project_client import settings_for_project
from orchestrator.secrets import store
from orchestrator.settings import get_settings
from tests.api_harness import build_app, client_for, make_settings, seed_project

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("deployment"),
    pytest.mark.asyncio(loop_scope="session"),
]

OPERATOR = "https://gitlab.corp.invalid"
OLD = "https://old.example.test"
NEW = "https://new.example.test"
SECRETS = ("GITLAB_CA_BUNDLE", "GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET")


@pytest.fixture(params=[False, True], ids=["single", "multi"])
def deployment(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, master_key: None
) -> Iterator[None]:
    monkeypatch.setenv("FACTORIAL_GITLAB__BASE_URL", OPERATOR)
    monkeypatch.setenv("FACTORIAL_MULTI_ORG__ENABLED", str(request.param).lower())

    async def fine(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(hosts, "_lookup_refusal", fine)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _project(session: AsyncSession, settings: dict[str, Any]) -> Project:
    project = await seed_project(session, f"group/{uuid4().hex[:8]}")
    project.settings = settings
    await session.flush()
    for name in (*SECRETS, "OTHER"):
        await store.put(session, project.id, name, f"old {name}")
    await session.commit()
    return project


async def _patch(
    session: AsyncSession, auth: dict[str, str], project: Project, **body: Any
) -> Response:
    async with client_for(build_app(make_settings(), session)) as client:
        answer = await client.patch(f"/api/projects/{project.id}", headers=auth, json=body)
    assert answer.status_code == 200, answer.text
    return answer


def _gl(base: str | None = None, **bag: str) -> dict[str, Any]:
    return {"forge": "gitlab", "gitlab": bag | ({} if base is None else {"base_url": base})}


MOVES = {
    "host": (_gl(OLD), _gl(NEW)),
    "scheme": (_gl("https://10.0.0.8"), _gl("http://10.0.0.8")),
    "port": (_gl(OLD), _gl(f"{OLD}:8443")),
    "blanked": (_gl(OLD), _gl("")),
    "left out": (_gl(OLD), _gl()),
    "bag empty": (_gl(OLD, bot_login="b"), {"forge": "gitlab", "gitlab": {}}),
    "bag null": (_gl(OLD), {"forge": "gitlab", "gitlab": None}),
    "path": (_gl(OLD), _gl(f"{OLD}/gitlab")),
    "another path": (_gl(f"{OLD}/a"), _gl(f"{OLD}/b")),
    "path case": (_gl(f"{OLD}/a"), _gl(f"{OLD}/A")),
    "path dropped": (_gl(f"{OLD}/a"), _gl(OLD)),
    "a path of the operator's": (_gl(), _gl(f"{OPERATOR}/a")),
    "from the operator's": (_gl(), _gl(NEW)),
    "from a blank": (_gl("  "), _gl(NEW)),
    "from github": ({"forge": "github"}, _gl(NEW)),
    "to github": (_gl(OLD), {"forge": "github", "gitlab": {"base_url": NEW}}),
    "to github, same server": (_gl(OLD), {"forge": "github", "gitlab": {"base_url": OLD}}),
    "to github, bag left out": (_gl(OLD), {"forge": "github"}),
    "to github, off the operator's": (_gl(), {"forge": "github"}),
    "on github": (
        {"forge": "github", "gitlab": {"base_url": OLD}},
        {"forge": "github", "gitlab": {"base_url": NEW}},
    ),
}

STAYS = {
    "same": (_gl(OLD), _gl(OLD, bot_login="bot")),
    "slash": (_gl(OLD), _gl(f"{OLD}/")),
    "case": (_gl(OLD), _gl("https://OLD.example.test")),
    "default port": (_gl(OLD), _gl(f"{OLD}:443")),
    "space": (_gl(OLD), _gl(f" {OLD} ")),
    "the operator's, written": (_gl(), _gl(OPERATOR)),
    "the operator's, blanked": (_gl(OPERATOR), _gl("")),
    "to gitlab": ({"forge": "github", "gitlab": {"base_url": OLD}}, _gl(OLD)),
    "path slash": (_gl(f"{OLD}/a"), _gl(f"{OLD}/a/")),
    "bag left out": (_gl(OLD), {"forge": "gitlab"}),
    "bag left out, on github": (
        {"forge": "github", "gitlab": {"base_url": OLD}},
        {"mcp_allowlist": []},
    ),
    "the operator's, spaces": (_gl("  "), _gl(OPERATOR)),
    "other keys": (_gl(OLD), {**_gl(OLD), "mcp_allowlist": []}),
}


@pytest.mark.parametrize("before,after", MOVES.values(), ids=MOVES)
async def test_a_move_to_another_server_removes_what_was_given_for_the_old(
    async_session: AsyncSession,
    auth: dict[str, str],
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    if "http://" in str(after) and get_settings().multi_org.enabled:
        pytest.skip("refused under multi-org")
    project = await _project(async_session, before)
    answer = await _patch(async_session, auth, project, settings=after)
    assert answer.json()["removed_secrets"] == list(SECRETS)
    assert await store.list_names(async_session, project.id) == ["OTHER"]
    assert await settings_for_project(async_session, project) is None


@pytest.mark.parametrize("before,after", STAYS.values(), ids=STAYS)
async def test_the_same_server_keeps_them(
    async_session: AsyncSession,
    auth: dict[str, str],
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    project = await _project(async_session, before)
    answer = await _patch(async_session, auth, project, settings=after)
    assert answer.json()["removed_secrets"] == []
    assert await store.list_names(async_session, project.id) == sorted([*SECRETS, "OTHER"])


async def test_a_write_that_leaves_the_bag_out_carries_all_of_it(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    project = await _project(async_session, _gl(OLD, bot_login="bot"))
    answer = await _patch(async_session, auth, project, settings={"mcp_allowlist": []})
    assert answer.json()["settings"] == {"mcp_allowlist": [], **_gl(OLD, bot_login="bot")}


async def test_a_carried_bag_s_host_is_not_looked_up_again(
    async_session: AsyncSession, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another key's write must not wait on, or fail with, a server it does not name."""
    project = await _project(async_session, _gl(f"https://{uuid4().hex}.example.test"))

    async def unreachable(*_: object, **__: object) -> None:
        raise hosts.HostLookupFailed("no answer")

    monkeypatch.setattr(hosts, "_lookup_refusal", unreachable)
    await _patch(async_session, auth, project, settings={"mcp_allowlist": []})


@pytest.mark.parametrize("stores_token", [True, False])
async def test_a_server_that_moves_while_the_settings_are_read_gets_no_client(
    async_session: AsyncSession,
    maker: async_sessionmaker[AsyncSession],
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    stores_token: bool,
) -> None:
    """Read the row, move the server, save the new token, read the secrets: the new token is not
    for the old server. The deployment's is not either, once the project left it."""
    if not stores_token:
        monkeypatch.setenv("FACTORIAL_GITLAB__TOKEN", "glpat-deployment")
        get_settings.cache_clear()
    old = OLD if stores_token else OPERATOR
    project = await _project(async_session, _gl(old))
    if not stores_token:
        await store.delete(async_session, project.id, "GITLAB_TOKEN")
        await async_session.commit()
    async with maker() as reading:
        mine = await reading.get(Project, project.id)
        assert mine is not None

        async def moves(*_: object, **__: object) -> str:
            await _patch(async_session, auth, project, settings=_gl(NEW))
            await store.put(async_session, project.id, "GITLAB_TOKEN", "new token")
            await async_session.commit()
            return old

        with monkeypatch.context() as patched:
            patched.setattr(project_client, "check_base_url", moves)
            assert await settings_for_project(reading, mine) is None
    async with maker() as reading:
        mine = await reading.get(Project, project.id)
        assert mine is not None
        resolved = await settings_for_project(reading, mine)
        assert resolved is not None
        assert (resolved.base_url, resolved.token.get_secret_value()) == (NEW, "new token")


async def test_a_write_of_anything_else_keeps_them(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    """A repository's URL names a host, and its path alone is kept."""
    project = await _project(async_session, _gl(OLD))
    answer = await _patch(
        async_session, auth, project, name=uuid4().hex, github_repo=f"{NEW}/group/app.git"
    )
    assert answer.json()["removed_secrets"] == []
    assert answer.json()["github_repo"] == "group/app"
    assert "GITLAB_TOKEN" in await store.list_names(async_session, project.id)
    resolved = await settings_for_project(async_session, project)
    assert resolved is not None and resolved.base_url == OLD


async def test_the_new_token_saved_after_the_move_is_kept(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    """As the Git source form saves: the settings, then each secret typed."""
    project = await _project(async_session, _gl(OLD))
    await _patch(async_session, auth, project, settings=_gl(NEW))
    async with client_for(build_app(make_settings(), async_session)) as client:
        saved = await client.put(
            f"/api/projects/{project.id}/secrets/GITLAB_TOKEN",
            headers=auth,
            json={"value": "new token"},
        )
    assert saved.status_code == 200, saved.text
    resolved = await settings_for_project(async_session, project)
    assert resolved is not None
    assert (resolved.base_url, resolved.token.get_secret_value()) == (NEW, "new token")
    assert resolved.ca_pem == ""


async def test_the_old_server_s_webhook_says_nothing_of_the_new(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    from datetime import UTC, datetime

    project = await _project(async_session, _gl(OLD))
    source = TicketSource(
        project_id=project.id,
        kind=TicketSourceKind.GITLAB,
        external_ref=project.github_repo,
        webhook_verified_at=datetime.now(UTC),
    )
    async_session.add(source)
    await async_session.flush()
    await _patch(async_session, auth, project, settings=_gl(OLD, bot_login="b"))
    assert source.webhook_verified_at is not None
    await _patch(async_session, auth, project, settings=_gl(NEW))
    assert source.webhook_verified_at is None


async def test_a_refused_move_removes_nothing(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    project = await _project(async_session, _gl(OLD))
    project_id = project.id
    async with client_for(build_app(make_settings(), async_session)) as client:
        for body in (
            {"settings": _gl("https://127.0.0.1")},
            {"settings": _gl(NEW), "github_repo": "nope"},
        ):
            answer = await client.patch(f"/api/projects/{project_id}", headers=auth, json=body)
            assert answer.status_code == 422, answer.text
    await async_session.rollback()
    assert "GITLAB_TOKEN" in await store.list_names(async_session, project_id)


@pytest.mark.parametrize("name", SECRETS)
async def test_a_secret_saved_during_a_move_waits_for_it(
    async_session: AsyncSession,
    maker: async_sessionmaker[AsyncSession],
    auth: dict[str, str],
    name: str,
) -> None:
    """Unserialized, a token saved beside a move could land after its removal was judged."""
    project = await _project(async_session, _gl(OLD))
    app = build_app(make_settings(), async_session)

    async def own() -> Any:
        async with maker() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db_session] = own
    app.dependency_overrides[account_sessions_dependency] = lambda: maker
    async with maker() as moving, client_for(app) as client:
        await moving.get(Project, project.id, with_for_update={"key_share": True})
        saving = asyncio.create_task(
            client.put(
                f"/api/projects/{project.id}/secrets/{name}", headers=auth, json={"value": "v"}
            )
        )
        await asyncio.sleep(0.4)
        assert not saving.done()
        await moving.commit()
        assert (await saving).status_code == 200
