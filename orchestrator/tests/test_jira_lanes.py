"""Jira Data Center runs a lane end to end, with GitHub and with GitLab as the code host, at a
site root and, with GitHub, under a context path.

The issue is `ABC-12` on the fake site (`tests.jira_fake`), and every tick reaches it as
production does: through the project's stored connection, its settings and its personal access
token, which the registration's `jira_connection` reads. Its users are usernames no code host
has, so nothing here passes because Jira shares a code host's numbers or logins. The project maps
the code host's `operator` to the user `alice`, and its process names `operator` as the
reviewer. A second process, `plan` alone, expects the agent's own comment on `ABC-12`; a Jira issue
is out of a run's reach (decision 112), so the run's `factorial-ticket` refuses and the step is
not delivered. The context-path lane's site answers only under `/jira`, so a request that leaves
it fails.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
from collections.abc import AsyncIterator, Mapping
from typing import Literal, Never
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.labels import LABEL_INTERRUPTED
from orchestrator.adapters.people import TRACKER_USERS_KEY
from orchestrator.adapters.registry import tracker_entry
from orchestrator.api.routes import webhooks
from orchestrator.config import ProcessConfig
from orchestrator.db.models import Event, Project, StepRunStatus, Ticket, TicketSource, TicketStatus
from orchestrator.events import EventType
from orchestrator.jira.client import (
    JIRA_ACCESS_TOKEN,
    JIRA_WEBHOOK_SECRET,
    JiraClient,
    JiraSettings,
)
from orchestrator.jira.connection import jira_connection
from orchestrator.jira.host import JiraTracker
from orchestrator.jira.webhook import SIGNATURE_HEADER
from orchestrator.mcp_server.context import ToolContext
from orchestrator.mcp_server.tools.tickets import run_ticket_create
from orchestrator.secrets import store
from orchestrator.worker.admission import admit_all
from runtime import ticket_command
from runtime.contract import RunStatus
from runtime.ticket_command import ENV_TICKET_KEY, ENV_TICKET_PATH, ENV_TICKET_REPO, PATH_NONE
from tests.api_harness import mcp_settings
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite, serve, wiki_text
from tests.reconcile_world import (
    World,
    _build_world,
    advance_to_gate,
    event_rows,
    event_types,
    run_tick,
    step_runs,
    ticket_row,
)
from tests.test_reference_lanes import (
    ACTOR,
    _merged,
    _reviewed_by_the_operator,
    _stop,
    _tool_ports,
    _verdict_process,
)

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("master_key"),
]

CodeHost = Literal["github", "gitlab"]
KEY = "ABC-12"
REF = "ABC"
#: The project's `tracker_users`: the code host's login on the left.
USERS = {"operator": "alice"}
#: A Jira that answers under a context path, as one behind a shared host does.
_CONTEXT_PATH_BASE = "https://acme.example/jira"
#: `(code host, Jira's base URL)` of each lane.
_LANES = [("github", JIRA_BASE), ("gitlab", JIRA_BASE), ("github", _CONTEXT_PATH_BASE)]
#: The world's code host still serves an issue of its own, which no tick of `ABC-12` reads.
_NO_ISSUE = "a tick read the code host's issue, not the Jira issue"
_INTERNAL = [{"key": "sd.public.comment", "value": {"internal": True}}]


@pytest.fixture(params=_LANES, ids=["github", "gitlab", "github-context-path"])
def lane(request: pytest.FixtureRequest) -> tuple[CodeHost, str]:
    return request.param


@pytest.fixture
def forge(lane: tuple[CodeHost, str]) -> CodeHost:
    return lane[0]


@pytest.fixture
async def site(
    lane: tuple[CodeHost, str],
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[JiraSite]:
    """A Jira site at the lane's base URL holding `ABC-12`, which a person opened for the
    factory, in front of every Jira client for one test. Its worlds are active, as admission
    needs, and go inactive after it: an admission pass in a later test on this worker reads
    every active project."""
    site = JiraSite(base=lane[1])
    site.add(
        KEY,
        title="Add a widget",
        body=wiki_text("please add a widget"),
        labels={"factorial:new"},
        assignee="alice",
    )
    serve(site, monkeypatch)
    yield site
    on_it = select(TicketSource.project_id).where(TicketSource.kind == "jira")
    async with maker() as session:
        await session.execute(update(Project).where(Project.id.in_(on_it)).values(active=False))
        await session.commit()


def _port(site: JiraSite) -> JiraTracker:
    """A port of its own over the site, to read back what the lane wrote as Jira answers it."""
    return JiraTracker(
        JiraClient(JiraSettings(base_url=site.base, token=SecretStr(JIRA_TOKEN), account=BOT))
    )


async def _world(
    maker: async_sessionmaker[AsyncSession],
    forge: CodeHost,
    site: JiraSite,
    *,
    admit: bool,
    config: ProcessConfig | None = None,
) -> World:
    name = f"jira-lane-{uuid4().hex[:8]}"
    world = await _build_world(
        maker,
        admit=admit,
        config=config if config is not None else _reviewed_by_the_operator(name),
        owner_at_admission="alice",
        tracker=_port(site),
        tracker_ticket=(KEY, REF),
        forge=forge,
        # The connection as connecting it stored it.
        settings={TRACKER_USERS_KEY: USERS, "jira": {"base_url": site.base, "account": BOT}},
    )
    async with world.sessions() as session:
        await store.put(session, world.project_id, JIRA_ACCESS_TOKEN, JIRA_TOKEN)
    return world


async def _ticket(world: World, key: str) -> Ticket:
    async with world.sessions() as session:
        ticket = await session.scalar(
            select(Ticket).where(Ticket.project_id == world.project_id, Ticket.external_key == key)
        )
    assert ticket is not None, f"{key} was never admitted"
    return ticket


def _unlabel(site: JiraSite, label: str) -> None:
    """A person removes `label` in Jira."""
    issue = site.issues[KEY]
    issue.labels = [name for name in issue.labels if name != label]


async def test_admission_reads_jira(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    world = await _world(maker, forge, site, admit=False)

    await admit_all(world.sessions, world.deps)

    ticket = await _ticket(world, KEY)
    assert (ticket.owner_at_admission, ticket.current_step) == ("alice", "plan")


async def test_a_step_advances_and_labels_land_on_the_issue(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    world = await _world(maker, forge, site, admit=True)
    # A person handed it on since admission, so the plan step handing it to `alice` is a write.
    site.issues[KEY].assignee = "bob"

    await advance_to_gate(world)

    assert (await ticket_row(world)).current_step == "spec_gate"
    issue = site.issues[KEY]
    assert "factorial:spec-review" in issue.labels
    assert issue.assignee == "alice"  # `operator`, translated
    said = [(c.author, c.body) for c in await _port(site).ticket_comments(REF, KEY)]
    assert (BOT, "Spec ready for review: https://github.test/pr/101") in said
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_park_and_release_by_label(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    world = await _world(maker, forge, site, admit=True)
    await run_tick(world)  # spawn
    await _stop(world)

    await run_tick(world)

    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    assert LABEL_INTERRUPTED in site.issues[KEY].labels
    await run_tick(world)
    assert EventType.AGENT_RESUMED not in await event_types(world), "the label still parks it"

    _unlabel(site, LABEL_INTERRUPTED)
    await run_tick(world)

    assert EventType.AGENT_RESUMED in await event_types(world)
    assert (await ticket_row(world)).status == TicketStatus.RUNNING
    assert len(world.adapter.resumed) == 1
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_a_gate_approval_merges_and_the_terminal_step_closes_through_a_transition(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    """A merge closes no Jira issue, so the terminal step's `closeTicket` closes `ABC-12`,
    through the workflow's transition to a done status."""
    world = await _world(maker, forge, site, admit=True)
    await advance_to_gate(world)
    world.github.approve("operator")

    await run_tick(world)  # approve, merge, enter `done`

    assert (await ticket_row(world)).current_step == "done"
    assert _merged(world) == [101]
    assert world.github.pulls[0].merged
    assert site.issues[KEY].category == "new", "a merge closes no Jira issue"

    await run_tick(world)  # the terminal step

    assert (await ticket_row(world)).status == TicketStatus.DONE
    issue = site.issues[KEY]
    assert (issue.category, issue.status, issue.resolution) == ("done", "Done", "Done")
    assert issue.labels == ["factorial:done"]
    assert ("POST", f"/rest/api/2/issue/{KEY}/transitions") in site.calls
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_a_ticket_is_created_through_the_mcp_tool(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    world = await _world(maker, forge, site, admit=True)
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

    created = site.issues["ABC-13"]
    assert (created.labels, created.assignee, created.creator) == (["factorial:new"], "alice", BOT)
    out = result.structured_content
    assert out is not None
    assert (out["ref"], out["url"]) == ("ABC#ABC-13", f"{site.base}/browse/ABC-13")

    await admit_all(world.sessions, world.deps)  # the pass the create woke

    assert (await _ticket(world, "ABC-13")).owner_at_admission == "alice"


async def test_a_jira_webhook_wakes_the_ticket(
    maker: async_sessionmaker[AsyncSession],
    forge: CodeHost,
    site: JiraSite,
    client: AsyncClient,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _world(maker, forge, site, admit=True)
    connected = await client.put(
        f"/api/projects/{world.project_id}/tracker-connection",
        headers=auth,
        json={
            "settings": {"base_url": site.base},
            "values": {JIRA_ACCESS_TOKEN: JIRA_TOKEN, JIRA_WEBHOOK_SECRET: "s3"},
        },
    )
    assert connected.status_code == 200, connected.text
    woken: list[int] = []

    async def wake_ticket(_session: AsyncSession, ticket_id: int) -> None:
        woken.append(ticket_id)

    monkeypatch.setattr(webhooks, "wake_ticket", wake_ticket)
    body = json.dumps(
        {"webhookEvent": "jira:issue_updated", "issue": {"id": "10001", "key": KEY}}
    ).encode()
    signature = hmac.new(b"s3", body, hashlib.sha256).hexdigest()

    answer = await client.post(
        f"/webhooks/trackers/jira/projects/{world.project_id}",
        content=body,
        headers={SIGNATURE_HEADER: f"sha256={signature}"},
    )

    assert answer.status_code == 202, answer.text
    assert woken == [world.ticket_id]
    async with world.sessions() as session:
        [row] = await session.scalars(
            select(Event).where(
                Event.project_id == world.project_id, Event.type == EventType.WEBHOOK_RECEIVED
            )
        )
        source = await session.scalar(
            select(TicketSource).where(TicketSource.project_id == world.project_id)
        )
    assert row.ticket_id == world.ticket_id
    assert row.details == {"tracker": "jira", "woke": "ticket", "jira_event": "jira:issue_updated"}
    assert source is not None and source.tracker_webhook_verified_at is not None


async def _verdict_world(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> tuple[World, dict[str, str]]:
    """`ABC-12` on the verdict process, its `plan` run spawned, and the environment the worker
    handed that run."""
    world = await _world(
        maker, forge, site, admit=True, config=_verdict_process(f"verdict-{uuid4().hex[:8]}")
    )
    await run_tick(world)
    (spec,) = world.adapter.spawns
    env = {name: value.get_secret_value() for name, value in spec.secrets.items()}
    return world, env


async def test_a_jira_run_gets_the_none_path_and_no_way_to_jira(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    """A Jira issue is never in the code repository, so its run is handed no path to it: no
    repository, no gateway values, no Jira token, and no route or egress rule for the site."""
    world, env = await _verdict_world(maker, forge, site)

    assert (env[ENV_TICKET_PATH], env[ENV_TICKET_KEY]) == (PATH_NONE, KEY)
    assert ENV_TICKET_REPO not in env
    assert JIRA_TOKEN not in env.values()
    assert not any(name.startswith(("FACTORIAL_GATEWAY", "JIRA_")) for name in env)
    (spec,) = world.adapter.spawns
    assert spec.secret_routes == () and spec.egress == ()


async def test_the_agents_ticket_command_refuses_and_jira_hears_nothing(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    world, env = await _verdict_world(maker, forge, site)
    before = list(site.comments.get(KEY, []))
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
    assert site.comments.get(KEY, []) == before
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_a_step_that_expects_the_agents_jira_comment_is_not_delivered(
    maker: async_sessionmaker[AsyncSession], forge: CodeHost, site: JiraSite
) -> None:
    """The cost decision 112 accepts: with no comment the run could post, its report of success
    alone leaves `plan` unmet."""
    world, _ = await _verdict_world(maker, forge, site)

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
    assert world.github.issue_reads == 0, _NO_ISSUE


async def test_the_dashboard_links_the_issue_to_jira(
    maker: async_sessionmaker[AsyncSession],
    forge: CodeHost,
    site: JiraSite,
    client: AsyncClient,
    auth: dict[str, str],
) -> None:
    """The dashboard fills the project's `ticket_url` with a key, and the ticket's issue route
    gives the port's own `ticket_href`; both name the issue's page on the site. That route
    also needs the code host's connection, which this app does not hold, so the port is built
    from the stored connection as the route builds it."""
    world = await _world(maker, forge, site, admit=True)

    project = await client.get(f"/api/projects/{world.project_id}", headers=auth)
    async with world.sessions() as session:
        stored = await session.get_one(Project, world.project_id)
        connection = await jira_connection(session, stored)

    assert project.status_code == 200, project.text
    detail = project.json()
    assert detail["tracker"]["ticket_url"] == f"{site.base}/browse/{{key}}"
    assert detail["forge"]["kind"] == forge
    assert connection is not None
    port = tracker_entry("jira").build(connection)
    assert port.ticket_href(REF, KEY) == f"{site.base}/browse/{KEY}"
    assert site.calls == []
