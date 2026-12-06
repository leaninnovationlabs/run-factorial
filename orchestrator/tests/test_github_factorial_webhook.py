"""The deployment's App has one webhook, so one secret signs the deliveries of every customer's
repository: what keeps them apart is the repository ID each project proved."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.deps import app_owner_dependency
from orchestrator.api.readiness import core_items, github_standing
from orchestrator.api.routes import webhooks
from orchestrator.api.services.github_connection import connection_out
from orchestrator.api.services.refs import ticket_source
from orchestrator.db.models import Event, Project, Ticket, TicketSource, TicketSourceKind
from orchestrator.github.connection import WEBHOOK_SECRET
from orchestrator.secrets import store
from orchestrator.secrets.crypto import DecryptionError
from orchestrator.settings import GitHubAppSettings, Settings
from tests.api_harness import build_app, client_for, make_settings, seed_connected, seed_project
from tests.test_api import sign
from tests.test_github_factorial_mode import APP, deployment

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("master_key", "deployment", "wakes"),
    pytest.mark.asyncio(loop_scope="session"),
]

__all__ = ["deployment"]

SHARED = APP.webhook_secret.get_secret_value()
SETTINGS = make_settings().model_copy(update={"github_app": APP})
UNSET = make_settings().model_copy(update={"github_app": GitHubAppSettings()})


class Owner:
    """The App is Acme's, once read. A read is GitHub's."""

    def __init__(self, login: str | None = "acme") -> None:
        self.login = login
        self.known: str | None = None
        self.reads = 0

    async def read(self) -> str | None:
        self.reads += 1
        self.known = self.login
        return self.known


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    def record(name: str) -> None:
        async def wake(*_: object, **__: object) -> None:
            sent.append(name)

        monkeypatch.setattr(webhooks, name, wake)

    for name in ("wake_ticket", "wake_fleet", "wake_admission"):
        record(name)
    return sent


def _name(stem: str = "repo") -> str:
    return f"Acme/{stem}-{uuid4().hex[:8]}"


def _id() -> int:
    return uuid4().int % 10**12


async def _source(session: AsyncSession, project: Project, repo: str | None = None) -> None:
    session.add(
        TicketSource(
            project_id=project.id,
            kind=TicketSourceKind.GITHUB,
            external_ref=repo or project.github_repo,
        )
    )
    await session.flush()


async def _shared(
    session: AsyncSession, repo: str, repo_id: int, *, intake: tuple[str, int] | None = None,
    **bag: Any,
) -> Project:
    project = await seed_project(session, repo)
    repositories = {repo.lower(): repo_id}
    if intake:
        repositories[intake[0].lower()] = intake[1]
    project.settings = {
        "github": {
            "mode": "factorial",
            "installations": {"acme": 7},
            "repositories": repositories,
            "code_repository": repo.lower(),
            "intake_repository": intake[0].lower() if intake else None,
            **bag,
        }
    }
    await _source(session, project, intake[0] if intake else None)
    return project


async def _post(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    secret: str = SHARED,
    event: str = "push",
    app_id: str = APP.app_id,
    settings: Settings = SETTINGS,
    host: str | None = None,
    owner: Owner | None = None,
) -> Response:
    body = json.dumps(payload).encode()
    headers = {"X-Hub-Signature-256": sign(body, secret), "X-GitHub-Event": event}
    if host is not None:
        headers["X-GitHub-Enterprise-Host"] = host
    app = build_app(settings, session)
    app.dependency_overrides[app_owner_dependency] = lambda: owner or Owner()
    async with client_for(app) as client:
        return await client.post(
            f"/webhooks/github/apps/{app_id}", content=body, headers=headers
        )


def _about(repo: str, repo_id: object) -> dict[str, Any]:
    return {"repository": {"full_name": repo, "id": repo_id}}


async def _seen(session: AsyncSession, project: Project) -> tuple[int, bool, bool]:
    """How many deliveries it recorded, and whether it is stamped verified and failed."""
    events = await session.execute(
        select(Event.id).where(
            Event.project_id == project.id, Event.type == "webhook_received"
        )
    )
    verified, failed = (
        await session.execute(
            select(TicketSource.webhook_verified_at, TicketSource.webhook_failed_at).where(
                TicketSource.project_id == project.id
            )
        )
    ).one()
    return len(events.all()), verified is not None, failed is not None


async def test_the_repository_s_id_and_name_pick_the_project(
    async_session: AsyncSession, wakes: list[str]
) -> None:
    repo, repo_id = _name(), _id()
    mine = await _shared(async_session, repo, repo_id)
    recreated = await _shared(async_session, repo, _id())
    renamed = await _shared(async_session, _name(), repo_id)

    response = await _post(async_session, _about(repo.upper(), repo_id))

    assert response.status_code == 202, response.text
    assert await _seen(async_session, mine) == (1, True, False)
    assert await _seen(async_session, recreated) == (0, False, False)
    assert await _seen(async_session, renamed) == (0, False, False)
    assert wakes == ["wake_fleet"]


@pytest.mark.parametrize("wrong", [None, True, "1", 1.0, [1], {"id": 1}])
async def test_an_id_that_is_no_integer_picks_nothing(
    async_session: AsyncSession, wrong: object
) -> None:
    repo = _name()
    project = await _shared(async_session, repo, 1)
    assert (await _post(async_session, _about(repo, wrong))).status_code == 202
    assert await _seen(async_session, project) == (0, False, False)


async def test_each_repository_wakes_by_the_role_it_was_proved_for(
    async_session: AsyncSession,
) -> None:
    code, issues, code_id, issues_id = _name("code"), _name("issues"), _id(), _id()
    project = await _shared(async_session, code, code_id, intake=(issues, issues_id))
    swapped = await _post(async_session, _about(code, issues_id))
    assert swapped.status_code == 202
    assert (await _seen(async_session, project))[0] == 0
    for repo, repo_id in ((code, code_id), (issues, issues_id)):
        assert (await _post(async_session, _about(repo, repo_id))).status_code == 202
    assert (await _seen(async_session, project))[0] == 2


async def test_a_held_project_is_never_woken(async_session: AsyncSession) -> None:
    repo, repo_id = _name(), _id()
    moved = await _shared(async_session, repo, repo_id, code_repository="acme/another")
    away = await _shared(async_session, repo, repo_id, base_url="https://ghe.corp.example")
    assert (await _post(async_session, _about(repo, repo_id))).status_code == 202
    for project in (moved, away):
        assert await _seen(async_session, project) == (0, False, False)


async def test_a_project_changed_to_a_repository_not_chosen_is_never_woken(
    async_session: AsyncSession,
) -> None:
    """Another member's edit names the victim's repository; the delivery is genuine."""
    victim, victim_id = _name("victim"), _id()
    project = await _shared(async_session, _name(), _id())
    project.github_repo = victim
    await async_session.flush()
    assert (await _post(async_session, _about(victim, victim_id))).status_code == 202
    assert (await _seen(async_session, project))[0] == 0


async def test_both_kinds_on_one_url_keep_their_own_secret(
    async_session: AsyncSession,
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    own = await seed_connected(async_session, repo, app_id=APP.app_id, secret="own")
    await _source(async_session, own)
    about = _about(repo, repo_id)

    assert (await _post(async_session, about, secret="own")).status_code == 202
    assert await _seen(async_session, own) == (1, True, False)
    assert await _seen(async_session, shared) == (0, False, False)

    assert (await _post(async_session, about)).status_code == 202
    assert await _seen(async_session, own) == (1, True, True)
    assert await _seen(async_session, shared) == (1, True, False)


async def test_an_app_project_wakes_for_the_app_owner_s_repositories_alone(
    async_session: AsyncSession, wakes: list[str]
) -> None:
    """The App's webhook secret signs every customer's deliveries, and a member can move the
    project onto any of their repositories."""
    for repo, theirs in ((_name(), False), (f"Victim/{uuid4().hex[:8]}", True)):
        own = await seed_connected(async_session, repo, app_id=APP.app_id, secret=SHARED)
        await _source(async_session, own)
        response = await _post(async_session, _about(repo, None))
        assert response.status_code == 202
        expected = (0, False, False) if theirs else (1, True, False)
        assert await _seen(async_session, own) == expected
        own.settings = {}
    assert wakes == ["wake_fleet"]


async def test_a_secret_of_its_own_wakes_no_customer_s_repository(
    async_session: AsyncSession,
) -> None:
    repo = f"Victim/{uuid4().hex[:8]}"
    for app_id in (APP.app_id, "0012", APP.client_id):
        own = await seed_connected(async_session, repo, app_id=app_id, secret="own")
        await _source(async_session, own)
        await _post(async_session, _about(repo, None), secret="own", app_id=app_id)
        assert await _seen(async_session, own) == (0, False, False)
        known = Owner()
        known.known = "acme"
        await _post(async_session, _about(repo, None), secret="bad", app_id=app_id, owner=known)
        assert await _seen(async_session, own) == (0, False, False)


async def test_the_owner_is_asked_only_once_a_signature_verifies(
    async_session: AsyncSession,
) -> None:
    repo = _name()
    own = await seed_connected(async_session, repo, app_id=APP.app_id, secret="own")
    await _source(async_session, own)
    owner = Owner()
    refused = await _post(async_session, _about(repo, 1), secret="bad", owner=owner)
    assert refused.status_code == 401 and owner.reads == 0
    unread = Owner(None)
    held = await _post(async_session, _about(repo, 1), secret="own", owner=unread)
    assert held.status_code == 503 and unread.reads == 1
    assert (await _seen(async_session, own))[:2] == (0, False)
    for _ in range(2):
        woken = await _post(async_session, _about(repo, 1), secret="own", owner=owner)
        assert woken.status_code == 202
    assert owner.reads == 1 and (await _seen(async_session, own))[:2] == (2, True)


async def test_the_owner_is_read_when_github_itself_signs(async_session: AsyncSession) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    theirs = f"Victim/{uuid4().hex[:8]}"
    own = await seed_connected(async_session, theirs, app_id=APP.app_id, secret="own")
    await _source(async_session, own)
    owner = Owner()
    assert (await _post(async_session, _about(theirs, 1), owner=owner)).status_code == 202
    assert owner.reads == 1 and await _seen(async_session, own) == (0, False, False)
    assert await _seen(async_session, shared) == (0, False, False)


async def test_no_project_is_blamed_while_the_owner_is_unknown(
    async_session: AsyncSession,
) -> None:
    own = await seed_connected(async_session, _name(), app_id=APP.app_id, secret="own")
    await _source(async_session, own)
    about = _about(own.github_repo, 1)
    for secret, status in (("bad", 401), (SHARED, 202)):
        answer = await _post(async_session, about, secret=secret, owner=Owner(None))
        assert answer.status_code == status
        assert await _seen(async_session, own) == (0, False, False)
    known = Owner()
    known.known = "acme"
    await _post(async_session, about, secret="bad", owner=known)
    assert await _seen(async_session, own) == (0, False, True)


async def test_an_app_id_postgres_cannot_take_is_a_client_error(
    async_session: AsyncSession,
) -> None:
    for app_id in ("%00", "12%00"):
        answer = await _post(async_session, _about(_name(), 1), app_id=app_id)
        assert answer.status_code == 400 and "app_id" in answer.text


@pytest.mark.parametrize("app_id", ["999", "Iv1.other"])
async def test_another_app_s_project_is_never_asked_about(
    async_session: AsyncSession, app_id: str
) -> None:
    repo = f"Elsewhere/{uuid4().hex[:8]}"
    own = await seed_connected(async_session, repo, app_id=app_id, secret="own")
    await _source(async_session, own)
    owner = Owner()
    response = await _post(
        async_session, _about(repo, None), secret="own", app_id=app_id, owner=owner
    )
    assert response.status_code == 202 and owner.reads == 0
    assert await _seen(async_session, own) == (1, True, False)


async def test_an_enterprise_server_s_project_is_never_asked_about(
    async_session: AsyncSession,
) -> None:
    """App IDs are unique only within one server."""
    repo, host = f"Elsewhere/{uuid4().hex[:8]}", "ghe.corp.example"
    own = await seed_connected(async_session, repo, app_id=APP.app_id, secret="own")
    bag = {"mode": "app", "app_id": APP.app_id, "base_url": f"https://{host}"}
    own.settings = {"github": bag}
    await _source(async_session, own)
    owner = Owner()
    about = _about(repo, None)
    response = await _post(async_session, about, secret="own", host=host, owner=owner)
    assert response.status_code == 202 and owner.reads == 0
    assert await _seen(async_session, own) == (1, True, False)


async def test_both_kinds_verify_when_they_share_a_secret(
    async_session: AsyncSession, wakes: list[str]
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    own = await seed_connected(async_session, repo, app_id=APP.app_id, secret=SHARED)
    await _source(async_session, own)
    assert (await _post(async_session, _about(repo, repo_id))).status_code == 202
    for project in (shared, own):
        assert await _seen(async_session, project) == (1, True, False)
    assert wakes == ["wake_fleet"]


async def test_an_undecryptable_secret_is_that_project_s_failure_alone(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    lost = await seed_connected(async_session, repo, app_id=APP.app_id, secret="lost")
    own = await seed_connected(async_session, repo, app_id=APP.app_id, secret="own")
    for project in (lost, own):
        await _source(async_session, project)
    real = store.get

    async def get(session: AsyncSession, project_id: int, name: str) -> Any:
        if project_id == lost.id:
            raise DecryptionError("secret failed authentication")
        return await real(session, project_id, name)

    monkeypatch.setattr(webhooks.store, "get", get)
    for secret in (SHARED, "own"):
        response = await _post(async_session, _about(repo, repo_id), secret=secret)
        assert response.status_code == 202
    assert (await _seen(async_session, shared))[0] == 1
    assert (await _seen(async_session, own))[0] == 1
    assert await _seen(async_session, lost) == (0, False, True)


@pytest.mark.parametrize("host", [None, "github.com", " GitHub.com "])
async def test_an_unverified_delivery_is_answered_alike_for_any_repository(
    async_session: AsyncSession, host: str | None
) -> None:
    repo = _name()
    await seed_connected(async_session, repo, app_id=APP.app_id, secret="own")
    answers = [
        await _post(async_session, _about(name, 1), secret="bad", host=host)
        for name in (repo, _name())
    ]
    assert {(a.status_code, a.text) for a in answers} == {
        (401, '{"detail":"bad webhook signature"}')
    }


@pytest.mark.parametrize("name", ["acme/\x00", "acme/\ud800", "acme/\udfff"])
async def test_a_name_postgres_cannot_take_is_a_client_error(
    async_session: AsyncSession, name: str
) -> None:
    assert (await _post(async_session, _about(name, 1), secret="bad")).status_code == 400


async def test_a_bad_signature_is_logged_once_a_gap_and_without_the_payload(
    async_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = 1000.0
    monkeypatch.setattr(webhooks.time, "monotonic", lambda: now)
    monkeypatch.setattr(webhooks, "_unverified_logged", None)

    async def lines() -> list[str]:
        caplog.clear()
        with caplog.at_level("WARNING", logger=webhooks.log.name):
            for _ in range(2):
                await _post(async_session, _about("acme/the-payload", 1), secret="bad")
        return [r.getMessage() for r in caplog.records if r.name == webhooks.log.name]

    [line] = await lines()
    assert "deployment's GitHub App" in line and "the-payload" not in line
    assert await lines() == []
    now += 60
    assert len(await lines()) == 1


async def test_a_delivery_signed_by_neither_is_refused_and_blames_no_shared_project(
    async_session: AsyncSession,
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id, app_id=APP.app_id)
    await store.put(async_session, shared.id, WEBHOOK_SECRET, "leftover")
    for secret in ("wrong", "leftover"):
        refused = await _post(async_session, _about(repo, repo_id), secret=secret)
        assert (refused.status_code, refused.json()["detail"]) == (401, "bad webhook signature")
    # The same answer for a repository nobody connected, so nothing tells them apart.
    unknown = await _post(async_session, _about(_name(), _id()), secret="wrong")
    assert (unknown.status_code, unknown.text) == (401, refused.text)
    assert await _seen(async_session, shared) == (0, False, False)


async def test_an_unverified_delivery_is_never_looked_up(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, repo_id = _name(), _id()
    await _shared(async_session, repo, repo_id)

    async def refuse(*_: object) -> Any:
        raise AssertionError("looked up before the signature")

    monkeypatch.setattr(webhooks, "proved_repositories", refuse)
    refused = await _post(async_session, _about(repo, repo_id), secret="wrong")
    assert refused.status_code == 401


async def test_the_deployment_s_secret_is_tried_once(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, repo_id = _name(), _id()
    projects = [await _shared(async_session, repo, repo_id) for _ in range(3)]
    tried: list[str] = []
    real = webhooks._verify  # pyright: ignore[reportPrivateUsage]

    def verify(secret: str, body: bytes, signature: str | None) -> None:
        tried.append(secret)
        real(secret, body, signature)

    monkeypatch.setattr(webhooks, "_verify", verify)
    assert (await _post(async_session, _about(repo, repo_id))).status_code == 202
    assert tried == [SHARED]
    for project in projects:
        assert (await _seen(async_session, project))[0] == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"app_id": "13"},
        {"app_id": "012"},
        {"app_id": ""},
        {"host": "ghe.corp.example"},
        {"host": "github.com"},
        {"settings": UNSET},
    ],
    ids=["other app", "leading zero", "no app", "enterprise", "named host", "unset"],
)
async def test_another_app_or_server_or_deployment_never_uses_the_secret(
    async_session: AsyncSession, changed: dict[str, Any]
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    response = await _post(async_session, _about(repo, repo_id), **changed)
    # As any App with no project on the repository: accepted, and silent. Naming github.com is
    # still github.com's delivery, and unverified.
    refused = {"": 404, "github.com": 401}
    key = changed.get("app_id", changed.get("host"))
    assert response.status_code == (refused.get(key, 202) if isinstance(key, str) else 202)
    assert await _seen(async_session, shared) == (0, False, False)


async def test_an_unset_app_signs_nothing_with_an_empty_secret(
    async_session: AsyncSession,
) -> None:
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    await _post(async_session, _about(repo, repo_id), secret="", settings=UNSET)
    assert await _seen(async_session, shared) == (0, False, False)


@pytest.mark.parametrize(
    "event", ["ping", "installation", "installation_repositories", "github_app_authorization"]
)
async def test_a_delivery_with_no_repository_reaches_no_shared_project(
    async_session: AsyncSession, wakes: list[str], event: str
) -> None:
    """Those name every customer or none. An App project's own stamp is as it was."""
    # A fresh App ID: such an event reads every `app` project on it, other tests' included.
    app = APP.model_copy(update={"app_id": str(_id())})
    settings = make_settings().model_copy(update={"github_app": app})

    async def post(secret: str, payload: dict[str, Any]) -> int:
        answer = await _post(
            async_session,
            payload,
            event=event,
            secret=secret,
            app_id=app.app_id,
            settings=settings,
        )
        return answer.status_code

    # No project at all: the deployment's secret still decides.
    assert await post("wrong", {}) == 401
    assert await post(SHARED, {}) == 202
    repo, repo_id = _name(), _id()
    shared = await _shared(async_session, repo, repo_id)
    # A repository beside such an event is not what it is about.
    for payload in ({}, _about(repo, repo_id)):
        assert await post(SHARED, payload) == 202
    assert await _seen(async_session, shared) == (0, False, False)

    own = await seed_connected(async_session, _name(), app_id=app.app_id, secret="own")
    await _source(async_session, own)
    assert await post(SHARED, {}) == 202
    assert await _seen(async_session, own) == (0, False, True)
    assert await post("own", {}) == 202
    assert await _seen(async_session, own) == (0, True, True)
    assert await post("wrong", {}) == 401
    assert await _seen(async_session, shared) == (0, False, False)
    assert wakes == []


async def test_a_verified_delivery_changes_no_ticket(async_session: AsyncSession) -> None:
    repo, repo_id = _name(), _id()
    project = await _shared(async_session, repo, repo_id)
    payload = {**_about(repo, repo_id), "action": "opened", "issue": {"number": 7}}
    response = await _post(async_session, payload, event="issues")
    assert response.status_code == 202
    tickets = await async_session.execute(select(Ticket).where(Ticket.project_id == project.id))
    assert tickets.all() == []


@pytest.mark.parametrize("reachable", [True, False])
async def test_the_webhook_row_asks_the_project_for_nothing(
    async_session: AsyncSession, reachable: bool
) -> None:
    """Whatever an earlier mode left stamped: that was another secret's result."""
    repo, repo_id = _name(), _id()
    project = await _shared(async_session, repo, repo_id)
    source = await ticket_source(async_session, project.id)
    assert source is not None
    for stamped in (False, True):
        if stamped:
            assert (await _post(async_session, _about(repo, repo_id))).status_code == 202
            await async_session.refresh(source)
        standing = await github_standing(
            async_session, project, source, webhook_reachable=reachable
        )
        assert standing is not None
        [row] = [
            item
            for item in core_items(source, [], [], None, standing)
            if item.key == "github_webhook"
        ]
        assert (row.state, row.summary) == ("ok", "managed by this deployment")
        assert row.detail is not None and "secret" not in row.detail


async def test_the_connection_shows_no_hook_to_set_up(async_session: AsyncSession) -> None:
    project = await _shared(async_session, _name(), _id())
    await store.put(async_session, project.id, WEBHOOK_SECRET, "leftover")
    out = await connection_out(
        async_session, project, base_url="https://factorial.example/factorial"
    )
    assert out.webhook_url == "" and out.webhook_secret_set is False
    assert SHARED not in out.model_dump_json()
