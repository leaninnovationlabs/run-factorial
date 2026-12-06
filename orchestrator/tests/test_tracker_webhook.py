"""A tracker that is not a code host verifies its own webhook and names the ticket it is about,
and a code host's delivery finds a ticket by the key grammar of the project's tracker."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.keys import PrReference
from orchestrator.adapters.registry import TrackerEntry, tracker_entry
from orchestrator.adapters.webhooks import TrackerWake, TrackerWebhook
from orchestrator.api.readiness import tracker_webhook_item
from orchestrator.db.models import Event, Project, Ticket, TicketSource
from orchestrator.github.connection import TOKEN_SECRET
from orchestrator.github.connection import WEBHOOK_SECRET as GITHUB_WEBHOOK_SECRET
from orchestrator.gitlab.project_client import WEBHOOK_SECRET_NAME as GITLAB_WEBHOOK_SECRET
from orchestrator.secrets import store
from orchestrator.secrets.crypto import DecryptionError
from tests.api_harness import seed_project, seed_ticket
from tests.tracker_entries import registered

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("master_key"),
]

#: The chime tracker's webhook credential; a code host's webhook secret is another row.
CHIME_SECRET = "CHIME_WEBHOOK_SECRET"
PROSE = "prose a person wrote"

_KEY = re.compile(r"CH-[1-9][0-9]{0,8}")
_BRANCH = re.compile(r"[^/]+/(CH-[1-9][0-9]{0,8})(?:-.*)?", re.DOTALL)


class _ChimeKeys:
    def parse(self, text: str) -> str | None:
        return text if _KEY.fullmatch(text) else None

    def in_branch(self, branch: str) -> str | None:
        found = _BRANCH.fullmatch(branch)
        return found.group(1) if found else None

    def in_source(self, key: str, ref: str) -> bool:
        return key.rpartition("-")[0] == "CH"

    def display(self, key: str) -> str:
        return key

    def pr_reference(self, key: str) -> PrReference:
        return PrReference(f"[{key}]", None)


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class _ChimeWebhook:
    """HMAC of the body in `X-Chime-Signature`; the body names its ticket under `key`."""

    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        signature = headers.get("X-Chime-Signature", "")
        return hmac.compare_digest(signature.encode(), _sign(secret, body).encode())

    def read(self, headers: Mapping[str, str], body: bytes) -> TrackerWake:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = {}
        key = payload.get("key")
        facts = payload.get("facts", {})
        return TrackerWake(
            key=key if isinstance(key, str) else None,
            may_admit=payload.get("action") in ("created", "updated"),
            facts={"action": payload["action"], **facts} if "action" in payload else facts,
        )


_CHIME_WEBHOOK = _ChimeWebhook()


def _chime_entry(
    kind: str = "chime", *, webhook: TrackerWebhook | None = _CHIME_WEBHOOK
) -> TrackerEntry:
    return TrackerEntry(
        kind=kind,
        name=kind.title(),
        keys=_ChimeKeys(),
        code_host=False,
        connection=kind,
        build=lambda _connection: None,  # type: ignore[arg-type,return-value]
        failure=lambda _exc: None,
        webhook=webhook,
        credentials=frozenset({"CHIME_TOKEN", CHIME_SECRET}),
        webhook_credential=None if webhook is None else CHIME_SECRET,
    )


async def _tracker_project(
    session: AsyncSession,
    *,
    kind: str = "chime",
    key: str = "CH-4",
    secret: str | None = "s3",
    forge: str = "github",
    code_repo: str | None = None,
    secret_ref: str | None = None,
    external_ref: str = "CH",
    gitlab_secret: str | None = None,
    github_secret: str | None = None,
) -> tuple[Project, Ticket]:
    """A project whose tickets live in a `kind` tracker and whose code lives on `forge`, with one
    open ticket `key`. `secret` is the tracker's webhook credential, None for none stored;
    `secret_ref` is what the ticket source names, which the tracker's URL never reads."""
    project = await seed_project(session, code_repo or f"grp/app-{uuid4().hex[:8]}")
    settings: dict[str, Any] = {"forge": forge}
    if forge == "gitlab":
        settings["gitlab"] = {"base_url": "https://gitlab.invalid"}
    if github_secret is not None:
        settings["github"] = {"mode": "token"}
    project.settings = settings
    session.add(
        TicketSource(
            project_id=project.id,
            kind=kind,
            external_ref=external_ref,
            webhook_secret_ref=secret_ref,
        )
    )
    await session.flush()
    if secret is not None:
        await store.put(session, project.id, CHIME_SECRET, secret)
    if gitlab_secret is not None:
        await store.put(session, project.id, GITLAB_WEBHOOK_SECRET, gitlab_secret)
    if github_secret is not None:
        await store.put(session, project.id, TOKEN_SECRET, "credential")
        await store.put(session, project.id, GITHUB_WEBHOOK_SECRET, github_secret)
    ticket = await seed_ticket(session, project, external_key=key)
    return project, ticket


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    """Each wake a delivery sends, in order."""
    from orchestrator.api.routes import webhooks

    calls: list[tuple[object, ...]] = []

    async def ticket_wake(session: AsyncSession, ticket_id: int) -> None:
        calls.append(("ticket", ticket_id))

    async def admission_wake(session: AsyncSession, *, project_id: int, issue: str) -> None:
        calls.append(("admit", project_id, issue))

    async def fleet_wake(session: AsyncSession, **_: object) -> None:
        calls.append(("fleet",))

    monkeypatch.setattr(webhooks, "wake_ticket", ticket_wake)
    monkeypatch.setattr(webhooks, "wake_admission", admission_wake)
    monkeypatch.setattr(webhooks, "wake_fleet", fleet_wake)
    return calls


def _url(project_id: int, kind: str = "chime") -> str:
    return f"/webhooks/trackers/{kind}/projects/{project_id}"


async def _post(
    client: AsyncClient, url: str, payload: Mapping[str, object], secret: str
) -> Response:
    body = json.dumps(payload).encode()
    return await client.post(url, content=body, headers={"X-Chime-Signature": _sign(secret, body)})


async def _rows(session: AsyncSession, project: Project) -> list[Event]:
    query = select(Event).where(Event.project_id == project.id, Event.type == "webhook_received")
    return list((await session.execute(query)).scalars())


async def _source(session: AsyncSession, project: Project) -> TicketSource:
    query = select(TicketSource).where(TicketSource.project_id == project.id)
    source = (await session.execute(query)).scalar_one()
    await session.refresh(source)
    return source


async def test_a_tracker_delivery_wakes_its_ticket(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    project, ticket = await _tracker_project(async_session, key="CH-4", secret="s3")
    payload = {"key": "CH-4", "action": "updated", "title": PROSE}

    with registered(_chime_entry()):
        answer = await _post(client, _url(project.id), payload, "s3")

    assert answer.status_code == 202, answer.text
    assert woken == [("ticket", ticket.id)]
    [row] = await _rows(async_session, project)
    assert row.ticket_id == ticket.id
    assert row.details == {"tracker": "chime", "woke": "ticket", "action": "updated"}
    assert (await _source(async_session, project)).tracker_webhook_verified_at is not None


async def test_a_tracker_delivery_that_fails_verification_wakes_nothing(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    project, _ = await _tracker_project(async_session, key="CH-4", secret="s3")

    with registered(_chime_entry()):
        answer = await _post(client, _url(project.id), {"key": "CH-4"}, "guess")

    assert answer.status_code == 401
    assert woken == []
    assert await _rows(async_session, project) == []
    source = await _source(async_session, project)
    assert (source.tracker_webhook_verified_at, source.tracker_webhook_failed_at is not None) == (
        None,
        True,
    )


async def test_a_tracker_delivery_stamps_its_own_columns(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    """A tracker off the code host sits beside the code host's own webhook. Its deliveries
    stamp their own columns, so neither row reports the other's health."""
    project, _ = await _tracker_project(async_session, key="CH-4", secret="s3")
    other, _ = await _tracker_project(async_session, key="CH-5", secret="s3")

    with registered(_chime_entry()):
        signed = await _post(client, _url(project.id), {"key": "CH-4"}, "s3")
        forged = await _post(client, _url(other.id), {"key": "CH-5"}, "guess")

    assert (signed.status_code, forged.status_code) == (202, 401)
    verified = await _source(async_session, project)
    assert verified.tracker_webhook_verified_at is not None
    assert (verified.webhook_verified_at, verified.tracker_webhook_failed_at) == (None, None)
    failed = await _source(async_session, other)
    assert failed.tracker_webhook_failed_at is not None
    assert (failed.webhook_failed_at, failed.tracker_webhook_verified_at) == (None, None)


_HOOK_URL = "https://factorial.example/webhooks/trackers/chime/projects/7"
_EARLIER = datetime(2026, 12, 1, tzinfo=UTC)
_LATER = _EARLIER + timedelta(hours=1)


@pytest.mark.parametrize(
    ("verified", "failed", "state", "summary"),
    [
        (None, None, "warn", "no delivery yet"),
        (_EARLIER, None, "ok", "verified"),
        (_EARLIER, _LATER, "warn", "the last delivery failed verification"),
        (_LATER, _EARLIER, "ok", "verified"),
    ],
    ids=["none", "verified", "failed-after", "verified-after"],
)
async def test_tracker_webhook_row_states(
    verified: datetime | None, failed: datetime | None, state: str, summary: str
) -> None:
    source = TicketSource(
        kind="chime",
        external_ref="CH",
        tracker_webhook_verified_at=verified,
        tracker_webhook_failed_at=failed,
    )

    row = tracker_webhook_item(source, _chime_entry(), webhook_url=_HOOK_URL)

    assert row is not None
    assert (row.key, row.state, row.summary) == ("tracker_webhook", state, summary)
    if verified is None:
        assert _HOOK_URL in (row.detail or "")


async def test_a_tracker_without_a_webhook_of_its_own_has_no_row() -> None:
    source = TicketSource(kind="github", external_ref="acme/app")

    assert tracker_webhook_item(source, tracker_entry("github"), webhook_url="") is None
    assert tracker_webhook_item(source, _chime_entry(webhook=None), webhook_url="") is None
    assert tracker_webhook_item(source, None, webhook_url="") is None


async def test_a_deployment_the_tracker_cannot_reach_needs_no_webhook() -> None:
    """The URL is empty when the deployment's address is a loopback one: polling alone reads
    the tracker, and nothing can be registered."""
    row = tracker_webhook_item(
        TicketSource(kind="chime", external_ref="CH"), _chime_entry(), webhook_url=""
    )

    assert row is not None and (row.state, row.summary) == ("ok", "not needed")


async def test_the_project_page_shows_the_tracker_webhook_row(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project, _ = await _tracker_project(async_session, key="CH-4", secret="s3")

    with registered(_chime_entry()):
        page = await client.get(f"/api/projects/{project.id}", headers=auth)

    assert page.status_code == 200, page.text
    rows = {row["key"]: row for row in page.json()["readiness"]}
    assert rows["tracker_webhook"]["state"] == "warn"


async def test_a_new_tracker_starts_with_no_delivery(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    """A delivery the old tracker made says nothing of the new one's webhook."""
    project, ticket = await _tracker_project(async_session, key="CH-4", secret="s3")
    ticket.closed_at = datetime.now(UTC)
    await async_session.flush()
    with registered(_chime_entry()):
        await _post(client, _url(project.id), {"key": "CH-4"}, "s3")
    with registered(_chime_entry()), registered(_chime_entry("bell")):
        moved = await client.put(
            f"/api/projects/{project.id}/ticket-source",
            headers=auth,
            json={"kind": "bell", "external_ref": "BL"},
        )

    assert moved.status_code == 200, moved.text
    source = await _source(async_session, project)
    assert (source.tracker_webhook_verified_at, source.tracker_webhook_failed_at) == (None, None)


class _RaisingWebhook(_ChimeWebhook):
    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        raise ValueError(f"cannot compare with {secret}")


async def test_a_verifier_that_raises_is_a_delivery_that_failed(
    client: AsyncClient,
    async_session: AsyncSession,
    woken: list[tuple[object, ...]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The verifier is the adapter's code. One that raises has verified nothing, so the answer is
    the same 401, never a 500, and only the exception's type is logged: its text may quote the
    secret."""
    caplog.set_level(logging.DEBUG)
    project, _ = await _tracker_project(async_session, secret="hook-s3cret")

    with registered(_chime_entry(webhook=_RaisingWebhook())):
        answer = await _post(client, _url(project.id), {"key": "CH-4"}, "hook-s3cret")

    assert (answer.status_code, answer.json()) == (401, {"detail": "bad webhook signature"})
    assert woken == []
    assert await _rows(async_session, project) == []
    source = await _source(async_session, project)
    assert (source.tracker_webhook_verified_at, source.tracker_webhook_failed_at is not None) == (
        None,
        True,
    )
    assert "ValueError" in caplog.text and "hook-s3cret" not in caplog.text


async def test_a_tracker_delivery_is_verified_with_the_trackers_credential_alone(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    """The secret the ticket source names is an ordinary project secret: the Secrets page writes
    it and a run that declares it receives it. A run holding it could sign a delivery, so it
    verifies nothing; the tracker's own credential does."""
    project, ticket = await _tracker_project(async_session, secret="s3", secret_ref="HOOK")
    await store.put(async_session, project.id, "HOOK", "a run's")
    payload = {"key": "CH-4", "action": "updated"}

    with registered(_chime_entry()):
        forged = await _post(client, _url(project.id), payload, "a run's")
        signed = await _post(client, _url(project.id), payload, "s3")

    assert (forged.status_code, signed.status_code) == (401, 202), forged.text
    assert woken == [("ticket", ticket.id)]
    assert len(await _rows(async_session, project)) == 1


@pytest.mark.parametrize(
    "refusal",
    [
        "missing project",
        "another kind",
        "not installed",
        "no webhook",
        "credential not stored",
    ],
)
async def test_a_tracker_url_answers_every_refusal_alike(
    client: AsyncClient,
    async_session: AsyncSession,
    woken: list[tuple[object, ...]],
    refusal: str,
) -> None:
    """Anyone can POST here, so a project that is missing, of another tracker or without a
    secret answers as a bad signature does, and a delivery that could not be checked stamps
    nothing. `bell` reads deliveries as chime does, so only the kind tells them apart."""
    project, _ = await _tracker_project(
        async_session,
        kind="silent" if refusal == "no webhook" else "chime",
        secret=None if refusal == "credential not stored" else "s3",
    )
    url = {
        "missing project": _url(2**62),
        "another kind": _url(project.id, "bell"),
        "not installed": _url(project.id, "nonesuch"),
        "no webhook": _url(project.id, "silent"),
    }.get(refusal, _url(project.id))

    with (
        registered(_chime_entry()),
        registered(_chime_entry("bell")),
        registered(_chime_entry("silent", webhook=None)),
    ):
        answer = await _post(client, url, {"key": "CH-4"}, "s3")

    assert (answer.status_code, answer.json()) == (401, {"detail": "bad webhook signature"})
    assert woken == []
    assert await _rows(async_session, project) == []
    source = await _source(async_session, project)
    assert (source.tracker_webhook_verified_at, source.tracker_webhook_failed_at) == (None, None)


async def test_a_tracker_secret_that_cannot_be_decrypted_is_one_that_failed(
    client: AsyncClient,
    async_session: AsyncSession,
    woken: list[tuple[object, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator.api.routes import webhooks

    project, _ = await _tracker_project(async_session, key="CH-4", secret="s3")

    async def get(session: AsyncSession, project_id: int, name: str) -> Any:
        raise DecryptionError("secret failed authentication")

    monkeypatch.setattr(webhooks.store, "get", get)
    with registered(_chime_entry()):
        answer = await _post(client, _url(project.id), {"key": "CH-4"}, "s3")

    assert (answer.status_code, answer.json()) == (401, {"detail": "bad webhook signature"})
    assert woken == []
    source = await _source(async_session, project)
    assert (source.tracker_webhook_verified_at, source.tracker_webhook_failed_at is not None) == (
        None,
        True,
    )


async def test_a_tracker_delivery_about_a_new_ticket_asks_admission(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    project, _ = await _tracker_project(async_session, key="CH-4")

    with registered(_chime_entry()):
        answer = await _post(client, _url(project.id), {"key": "CH-5", "action": "created"}, "s3")

    assert answer.status_code == 202
    assert woken == [("admit", project.id, "CH-5")]
    [row] = await _rows(async_session, project)
    assert (row.ticket_id, row.details["woke"]) == (None, "admission")


@pytest.mark.parametrize(
    ("key", "action"),
    [
        (None, "created"),
        ("ch-4", "created"),
        ("CH-04", "created"),
        ("CH-4 ", "created"),
        ("#CH-4", "created"),
        ("CH-4\x00", "created"),
        ("CH-" + "1" * 63, "created"),
        ("CH-5", "deleted"),
    ],
)
async def test_a_delivery_that_names_no_ticket_the_tracker_writes_wakes_the_fleet(
    client: AsyncClient,
    async_session: AsyncSession,
    woken: list[tuple[object, ...]],
    key: str | None,
    action: str,
) -> None:
    """Only a key spelt exactly as the tracker writes it names a ticket or is worth admission:
    the ticket lookup matches it exactly, and admission refuses any other spelling anyway.
    `CH-5` is a key, but a deletion cannot make it admissible."""
    project, _ = await _tracker_project(async_session, key="CH-4")
    payload = {"key": key, "action": action} if key is not None else {"action": action}

    with registered(_chime_entry()):
        answer = await _post(client, _url(project.id), payload, "s3")

    assert answer.status_code == 202
    assert woken == [("fleet",)]
    [row] = await _rows(async_session, project)
    assert (row.ticket_id, row.details) == (
        None,
        {"tracker": "chime", "woke": "project", "action": action},
    )


async def test_a_tracker_s_facts_never_take_the_receiver_s_own_fields(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    project, ticket = await _tracker_project(async_session, key="CH-4")
    forged = {
        "woke": "forged",
        "tracker": "github",
        "ticket_id": 1,
        "step_run_id": 1,
        "project_id": 1,
        "type": "x",
        "session": "x",
    }

    with registered(_chime_entry()):
        answer = await _post(
            client, _url(project.id), {"key": "CH-4", "action": "updated", "facts": forged}, "s3"
        )

    assert answer.status_code == 202, answer.text
    [row] = await _rows(async_session, project)
    assert (row.type, row.ticket_id, row.step_run_id) == ("webhook_received", ticket.id, None)
    assert row.details == {"tracker": "chime", "woke": "ticket", "action": "updated"}


def _push(repo: str, ref: str) -> dict[str, object]:
    return {"object_kind": "push", "project": {"path_with_namespace": repo}, "ref": ref}


async def test_a_gitlab_push_wakes_a_ticket_whose_tracker_is_elsewhere(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    repo = f"grp/app-{uuid4().hex[:8]}"
    project, ticket = await _tracker_project(
        async_session, key="CH-4", forge="gitlab", code_repo=repo, gitlab_secret="g1"
    )

    with registered(_chime_entry()):
        answer = await client.post(
            "/webhooks/gitlab",
            json=_push(repo, "refs/heads/spec/CH-4-login"),
            headers={"X-Gitlab-Token": "g1"},
        )

    assert answer.status_code == 202, answer.text
    assert woken == [("ticket", ticket.id)]
    [row] = await _rows(async_session, project)
    assert row.ticket_id == ticket.id


async def test_a_github_push_reads_the_branch_with_the_project_tracker_s_grammar(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    project, ticket = await _tracker_project(async_session, key="CH-4", github_secret="h1")
    body = json.dumps(
        {"ref": "refs/heads/spec/CH-4-login", "repository": {"full_name": project.github_repo}}
    ).encode()

    with registered(_chime_entry()):
        answer = await client.post(
            f"/webhooks/github/projects/{project.id}",
            content=body,
            headers={"X-Hub-Signature-256": _sign("h1", body), "X-GitHub-Event": "push"},
        )

    assert answer.status_code == 202, answer.text
    assert woken == [("ticket", ticket.id)]


async def test_a_gitlab_issue_is_never_a_ticket_of_a_tracker_elsewhere(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    """The code repository's own issues are not the project's tickets, so one opened there asks
    no admission, whatever number it has."""
    repo = f"grp/app-{uuid4().hex[:8]}"
    project, _ = await _tracker_project(
        async_session, key="CH-4", forge="gitlab", code_repo=repo, gitlab_secret="g1"
    )
    issue = {
        "object_kind": "issue",
        "project": {"path_with_namespace": repo},
        "object_attributes": {"iid": 4, "action": "open"},
    }

    with registered(_chime_entry()):
        answer = await client.post("/webhooks/gitlab", json=issue, headers={"X-Gitlab-Token": "g1"})

    assert answer.status_code == 202, answer.text
    assert woken == [("fleet",)]
    [row] = await _rows(async_session, project)
    assert (row.ticket_id, row.details["woke"]) == (None, "project")


async def test_a_github_issue_is_never_a_ticket_of_a_tracker_elsewhere(
    client: AsyncClient, async_session: AsyncSession, woken: list[tuple[object, ...]]
) -> None:
    """Even when the tracker's reference spells the code repository's name."""
    repo = f"grp/app-{uuid4().hex[:8]}"
    project, _ = await _tracker_project(
        async_session, key="CH-4", code_repo=repo, external_ref=repo, github_secret="h1"
    )
    body = json.dumps(
        {"action": "opened", "issue": {"number": 4}, "repository": {"full_name": repo}}
    ).encode()

    with registered(_chime_entry()):
        answer = await client.post(
            f"/webhooks/github/projects/{project.id}",
            content=body,
            headers={"X-Hub-Signature-256": _sign("h1", body), "X-GitHub-Event": "issues"},
        )

    assert answer.status_code == 202, answer.text
    assert woken == [("fleet",)]
