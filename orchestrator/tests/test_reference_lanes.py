"""The reference tracker runs a lane end to end, with GitHub and with GitLab as the code host.

Its ticket is `REF-12` and its users are account ids, so nothing here passes because a tracker
shares a code host's numbers or logins. The project maps the code host's `operator` to the
tracker's `acc-1`, and its process names `operator` as the reviewer: the plan step hands the
ticket to `acc-1`, and the gate takes `operator`'s approval on the pull request. A second
process, `plan` alone, waits on a comment on `REF-12`, which no path lets the run post: its
`factorial-ticket` refuses, and the run's own report of success leaves the step unmet.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from typing import Literal, Never
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.labels import LABEL_INTERRUPTED
from orchestrator.adapters.people import TRACKER_USERS_KEY
from orchestrator.api.deps import ApiGitHub
from orchestrator.api.routes import webhooks
from orchestrator.api.services.actor import Actor
from orchestrator.config import ProcessConfig
from orchestrator.db.models import Event, Project, StepRunStatus, Ticket, TicketSource, TicketStatus
from orchestrator.events import EventType, RequestedVia, append
from orchestrator.mcp_server.context import McpDeps, ToolContext
from orchestrator.mcp_server.tools.tickets import run_ticket_create
from orchestrator.worker.admission import admit_all
from runtime import ticket_command
from runtime.contract import RunStatus
from runtime.ticket_command import ENV_TICKET_KEY, ENV_TICKET_PATH, ENV_TICKET_REPO, PATH_NONE
from tests.api_harness import mcp_settings, port
from tests.reconcile_world import (
    World,
    _build_world,
    _process,
    advance_to_gate,
    event_rows,
    event_types,
    run_tick,
    step_runs,
    ticket_row,
)
from tests.reference_tracker import (
    REFERENCE_KIND,
    REFERENCE_TOKEN,
    REFERENCE_WEBHOOK_SECRET,
    SIGNATURE_HEADER,
    ReferenceTracker,
    reference_entry,
    sign,
)
from tests.tracker_entries import registered

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

CodeHost = Literal["github", "gitlab"]
KEY = "REF-12"
#: The project's `tracker_users`: the code host's login on the left.
USERS = {"operator": "acc-1"}
#: The world's code host still serves an issue of its own, which no tick of `REF-12` reads.
_NO_ISSUE = "a tick read the code host's issue, not the tracker's ticket"
#: What the verdict process's `plan` step must have said on its ticket.
VERDICT = "## Verdict"
ACTOR = Actor(by="dev@example.com", via=RequestedVia.MCP, mcp_token_id=None)


@pytest.fixture(params=["github", "gitlab"])
def forge(request: pytest.FixtureRequest) -> CodeHost:
    return request.param


@pytest.fixture
async def tracker(maker: async_sessionmaker[AsyncSession]) -> AsyncIterator[ReferenceTracker]:
    """A reference tracker holding `REF-12`, which a person opened for the factory, registered
    for one test and gone after it. Its worlds are active, as admission needs, and go inactive
    with it: an admission pass in a later test on this worker reads every active project."""
    tracker = ReferenceTracker()
    # Two assignees, so the plan step handing the ticket to `acc-1` alone is a write.
    tracker.add(
        KEY,
        title="Add a widget",
        body="please add a widget",
        labels={"factorial:new"},
        assignees=("acc-1", "acc-2"),
    )
    with registered(reference_entry(tracker)):
        yield tracker
    on_it = select(TicketSource.project_id).where(TicketSource.kind == REFERENCE_KIND)
    async with maker() as session:
        await session.execute(update(Project).where(Project.id.in_(on_it)).values(active=False))
        await session.commit()


def _reviewed_by_the_operator(name: str) -> ProcessConfig:
    cfg = _process(name).model_dump(mode="json", by_alias=True)
    cfg["roles"]["reviewers"] = ["operator"]
    return ProcessConfig.model_validate(cfg)


def _verdict_process(name: str) -> ProcessConfig:
    """`plan` alone, delivered by the agent's comment on its ticket, and then `done`."""
    cfg = _reviewed_by_the_operator(name).model_dump(mode="json", by_alias=True)
    plan = cfg["steps"][0]
    plan.update(postconditions=f'issue_comment_contains("{VERDICT}")', next="done", onSuccess=None)
    cfg["steps"] = [plan]
    return ProcessConfig.model_validate(cfg)


async def _world(
    maker: async_sessionmaker[AsyncSession],
    tracker: ReferenceTracker,
    forge: CodeHost,
    *,
    admit: bool,
    config: ProcessConfig | None = None,
) -> World:
    name = f"ref-lane-{uuid4().hex[:8]}"
    return await _build_world(
        maker,
        admit=admit,
        config=config if config is not None else _reviewed_by_the_operator(name),
        owner_at_admission="acc-1",
        tracker=tracker,
        forge=forge,
        settings={TRACKER_USERS_KEY: USERS},
    )


async def _reference_world(
    maker: async_sessionmaker[AsyncSession], tracker: ReferenceTracker, forge: CodeHost
) -> World:
    """`REF-12` admitted, its plan step not yet started."""
    return await _world(maker, tracker, forge, admit=True)


async def _ticket(world: World, key: str) -> Ticket:
    async with world.sessions() as session:
        ticket = await session.scalar(
            select(Ticket).where(Ticket.project_id == world.project_id, Ticket.external_key == key)
        )
    assert ticket is not None, f"{key} was never admitted"
    return ticket


def _merged(world: World) -> list[int]:
    """The pull requests merged, as the code host saw each merge."""
    if world.gitlab is not None:
        return [number for number, _ in world.gitlab.merges]
    return [number for kind, number in world.projector.calls if kind == "merge_pr"]


def _unlabel(tracker: ReferenceTracker, label: str) -> None:
    """A person removes `label` on the tracker."""
    ticket = tracker.tickets[KEY]
    tracker.tickets[KEY] = replace(ticket, labels=ticket.labels - {label})


async def _stop(world: World) -> None:
    """A person's Stop, as the dashboard's route records it."""
    (run,) = await step_runs(world)
    async with world.sessions() as session:
        await append(
            session,
            type=EventType.INTERRUPT_REQUESTED,
            project_id=world.project_id,
            ticket_id=world.ticket_id,
            step_run_id=run.id,
            requested_via="dashboard",
        )


def _tool_ports(world: World) -> McpDeps:
    """The MCP tools reach the world's code host; the tracker is the registered one."""
    github = world.project_github
    return McpDeps(
        github=port(
            ApiGitHub(client=github.client, contents=github.contents, bot_login=github.bot_login)
        ),
        gitlab=port(world.gitlab.client() if world.gitlab is not None else None),
    )


async def test_admission_reads_the_reference_tracker(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    world = await _world(maker, tracker, forge, admit=False)

    await admit_all(world.sessions, world.deps)

    ticket = await _ticket(world, KEY)
    assert (ticket.owner_at_admission, ticket.current_step) == ("acc-1", "plan")


async def test_a_step_advances_and_labels_land_on_the_ticket(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    world = await _reference_world(maker, tracker, forge)

    await advance_to_gate(world)

    assert (await ticket_row(world)).current_step == "spec_gate"
    ticket = tracker.tickets[KEY]
    assert "factorial:spec-review" in ticket.labels
    assert ticket.assignees == ("acc-1",)  # `operator`, translated
    said = [(c.author, c.body) for c in tracker.comments[KEY]]
    assert ("ref-bot", "Spec ready for review: https://github.test/pr/101") in said
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_park_and_release_by_label(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    world = await _reference_world(maker, tracker, forge)
    await run_tick(world)  # spawn
    await _stop(world)

    await run_tick(world)

    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    assert LABEL_INTERRUPTED in tracker.tickets[KEY].labels
    await run_tick(world)
    assert EventType.AGENT_RESUMED not in await event_types(world), "the label still parks it"

    _unlabel(tracker, LABEL_INTERRUPTED)
    await run_tick(world)

    assert EventType.AGENT_RESUMED in await event_types(world)
    assert (await ticket_row(world)).status == TicketStatus.RUNNING
    assert len(world.adapter.resumed) == 1
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_a_gate_approval_merges_and_the_terminal_step_closes(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    """The merge closes nothing on a tracker that does not close on merge, so the terminal
    step's `closeTicket` is what closes `REF-12`. The approval is of the head that merges, and
    nothing is pushed after it, so neither host's rule for a push after an approval applies."""
    world = await _reference_world(maker, tracker, forge)
    await advance_to_gate(world)
    world.github.approve("operator")

    await run_tick(world)  # approve, merge, enter `done`

    assert (await ticket_row(world)).current_step == "done"
    assert _merged(world) == [101]
    assert world.github.pulls[0].merged
    assert tracker.tickets[KEY].state == "open", "a merge closes no reference ticket"

    await run_tick(world)  # the terminal step

    ticket = await ticket_row(world)
    assert ticket.status == TicketStatus.DONE
    assert tracker.tickets[KEY].state == "closed"
    assert tracker.tickets[KEY].labels == {"factorial:done"}
    assert tracker.writes_log[-1] == ("close", KEY)
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_a_ticket_is_created_through_the_mcp_tool(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    world = await _reference_world(maker, tracker, forge)
    async with world.sessions() as session:
        project = await session.get_one(Project, world.project_id)
        tools = ToolContext(
            session=session,
            settings=mcp_settings(),
            deps=_tool_ports(world),
            organization_id=project.organization_id,
        )
        result = await run_ticket_create(
            tools,
            ACTOR,
            project=project.name,
            title="Add a gadget",
            assignee="operator",
            body="please add a gadget",
            process=None,
            idempotency_key=None,
        )

    created = tracker.tickets["REF-13"]
    assert (created.labels, created.assignees) == ({"factorial:new"}, ("acc-1",))
    out = result.structured_content
    assert out is not None
    assert (out["ref"], out["url"]) == ("REF#REF-13", "https://tracker.example/browse/REF-13")

    await admit_all(world.sessions, world.deps)  # the pass the create woke

    assert (await _ticket(world, "REF-13")).owner_at_admission == "acc-1"


@pytest.mark.usefixtures("master_key")
async def test_a_tracker_webhook_wakes_the_ticket(
    maker: async_sessionmaker[AsyncSession],
    forge: CodeHost,
    tracker: ReferenceTracker,
    client: AsyncClient,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _reference_world(maker, tracker, forge)
    connected = await client.put(
        f"/api/projects/{world.project_id}/tracker-connection",
        headers=auth,
        json={"values": {REFERENCE_TOKEN: "ref-token", REFERENCE_WEBHOOK_SECRET: "s3"}},
    )
    assert connected.status_code == 200, connected.text
    woken: list[int] = []

    async def wake_ticket(_session: AsyncSession, ticket_id: int) -> None:
        woken.append(ticket_id)

    monkeypatch.setattr(webhooks, "wake_ticket", wake_ticket)
    body = json.dumps({"key": KEY, "action": "updated"}).encode()

    answer = await client.post(
        f"/webhooks/trackers/reference/projects/{world.project_id}",
        content=body,
        headers={SIGNATURE_HEADER: sign("s3", body)},
    )

    assert answer.status_code == 202, answer.text
    assert woken == [world.ticket_id]
    async with world.sessions() as session:
        [row] = await session.scalars(
            select(Event).where(
                Event.project_id == world.project_id, Event.type == EventType.WEBHOOK_RECEIVED
            )
        )
    assert row.ticket_id == world.ticket_id
    assert row.details == {"tracker": "reference", "woke": "ticket", "action": "updated"}


async def test_the_dashboard_links_the_ticket_to_the_tracker(
    maker: async_sessionmaker[AsyncSession],
    forge: CodeHost,
    tracker: ReferenceTracker,
    client: AsyncClient,
    auth: dict[str, str],
) -> None:
    world = await _reference_world(maker, tracker, forge)

    answer = await client.get(f"/api/projects/{world.project_id}", headers=auth)

    assert answer.status_code == 200, answer.text
    detail = answer.json()
    assert detail["tracker"]["ticket_url"] == "https://tracker.example/browse/{key}"
    assert detail["forge"]["kind"] == forge


async def _verdict_world(
    maker: async_sessionmaker[AsyncSession], tracker: ReferenceTracker, forge: CodeHost
) -> tuple[World, dict[str, str]]:
    """`REF-12` on the verdict process, its `plan` run spawned, and the environment the worker
    handed that run."""
    world = await _world(
        maker, tracker, forge, admit=True, config=_verdict_process(f"verdict-{uuid4().hex[:8]}")
    )
    await run_tick(world)
    (spec,) = world.adapter.spawns
    env = {name: value.get_secret_value() for name, value in spec.secrets.items()}
    return world, env


async def test_a_reference_tracker_run_gets_the_none_path_and_no_gateway_values(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    world, env = await _verdict_world(maker, tracker, forge)

    assert (env[ENV_TICKET_PATH], env[ENV_TICKET_KEY]) == (PATH_NONE, KEY)
    assert ENV_TICKET_REPO not in env
    assert not any(name.startswith("FACTORIAL_GATEWAY") for name in env)
    (spec,) = world.adapter.spawns
    assert spec.secret_routes == () and spec.egress == ()


async def test_the_agents_ticket_command_refuses_and_calls_nothing(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    _, env = await _verdict_world(maker, tracker, forge)
    called: list[str] = []

    def send(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> Never:
        called.append(url)
        raise AssertionError(f"{method} {url} was called")

    for argv, stdin in ((["view"], b""), (["comment", "--body-file", "-"], b"## Verdict")):
        err = io.StringIO()
        code = ticket_command.main(
            argv, env=env, stdin=io.BytesIO(stdin), stdout=io.StringIO(), stderr=err, send=send
        )
        assert code == 1 and "outside the repository" in err.getvalue()
    assert called == []


async def test_a_run_that_does_not_comment_does_not_deliver_the_step(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, tracker: ReferenceTracker
) -> None:
    """The twin of the case above with no comment: the run's report of success alone leaves
    `plan` unmet."""
    world, _ = await _verdict_world(maker, tracker, forge)

    world.adapter.complete(RunStatus.SUCCEEDED)
    await run_tick(world)

    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.FAILED
    assert (await ticket_row(world)).current_step == "plan"
    (failed,) = [
        row.details
        for row in await event_rows(world)
        if row.type == EventType.POSTCONDITION_FAILED
    ]
    assert any("issue_comment_contains" in reason for reason in failed["failures"])
