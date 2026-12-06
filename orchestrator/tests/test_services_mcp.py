"""The transport-neutral services (`api/services`) that the dashboard routes and the MCP tools
share."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastmcp.exceptions import ToolError
from githubkit.exception import RequestFailed
from githubkit.response import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.bindings import Bindings, ProjectBindings
from orchestrator.adapters.keys import NUMERIC_KEYS, PrReference
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.people import IDENTITY, People
from orchestrator.adapters.registry import TrackerEntry, people_of
from orchestrator.adapters.split import SourceForge, SourceTracker
from orchestrator.api.deps import settings_dependency
from orchestrator.api.main import create_app
from orchestrator.api.services.actor import Actor
from orchestrator.api.services.errors import (
    Conflict,
    Invalid,
    NotFound,
    Unavailable,
    UpstreamFailed,
    render,
)
from orchestrator.api.services.intake import CreatedTicket, _args_digest, create_ticket
from orchestrator.api.services.organizations import default_organization_id
from orchestrator.api.services.refs import (
    resolve_issue,
    resolve_project,
    resolve_ticket,
    spell_ref,
)
from orchestrator.db.models import (
    Event,
    McpAccess,
    ProcessVersion,
    Project,
    TicketSource,
    TicketSourceKind,
    TicketStatus,
    intake_repo,
)
from orchestrator.events import EventType, RequestedVia
from orchestrator.events.read_models import blocked_on, select_tickets
from orchestrator.events.writer import append
from orchestrator.factorial import DEFAULT_KEY
from orchestrator.github import IssueState, SnapshotState
from orchestrator.github.issues import marker_line
from orchestrator.gitlab.client import GitLabError
from orchestrator.mcp_server import context
from orchestrator.mcp_server.context import McpDeps, ToolContext
from orchestrator.mcp_server.tools.tickets import _created_out, run_ticket_create
from tests.api_harness import (
    mcp_client,
    mcp_deps_for,
    mcp_settings,
    seed_mcp_token,
    seed_project,
    seed_ticket,
)
from tests.reconcile_world import _process
from tests.reference_tracker import (
    REFERENCE_KEYS,
    REFERENCE_KIND,
    ReferenceTracker,
    reference_entry,
)
from tests.tracker_entries import registered

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_resolve_project_refuses_a_repo_two_projects_read_issues_from(
    async_session: AsyncSession,
) -> None:
    """One project reads issues from its own repo. The other names that repo as its ticket
    source. Either guess would exit, un-block or open issues on a project the caller did not
    mean, so the ref is refused and both names come back. Naming the project settles it."""
    shared = f"acme/intake-{uuid4().hex[:12]}"
    own = await seed_project(async_session, repo=shared)
    other = await seed_project(async_session)
    async_session.add(
        TicketSource(project_id=other.id, kind=TicketSourceKind.GITHUB, external_ref=shared)
    )
    await async_session.flush()
    ours = await default_organization_id(async_session)

    with pytest.raises(Invalid) as refused:
        await resolve_project(async_session, ours, shared.upper())
    with pytest.raises(Invalid) as unguessed:
        await resolve_issue(async_session, ours, f"{shared}#5", None)
    named = await resolve_issue(async_session, ours, f"{shared.upper()}#5", other.name)

    assert set(refused.value.candidates) == {own.name, other.name}
    assert set(unguessed.value.candidates) == {own.name, other.name}
    assert (named.project.id, named.repo, named.key) == (other.id, shared, "5")
    with pytest.raises(Invalid, match="not in project"):
        await resolve_issue(
            async_session, ours, f"{shared}#5", (await seed_project(async_session)).name
        )


async def test_resolve_project_takes_the_id_its_dashboard_page_shows(
    async_session: AsyncSession,
) -> None:
    """`/projects/3` names the project by its id, so `id:3` resolves it as `id:N` does a ticket.
    An id no row has is not found; one too long for the key is not found either, rather than an
    error from the database."""
    project = await seed_project(async_session)
    ours = await default_organization_id(async_session)

    found = await resolve_project(async_session, ours, f"id:{project.id}")

    assert found.id == project.id
    with pytest.raises(NotFound, match="No project has ID"):
        await resolve_project(async_session, ours, f"id:{project.id + 1_000_000}")
    with pytest.raises(NotFound, match="No project"):
        await resolve_project(async_session, ours, "id:" + "9" * 30)
    # A bare number is a name, never a guessed id, but the refusal says how to pass the id.
    with pytest.raises(NotFound) as bare:
        await resolve_project(async_session, ours, str(project.id))
    assert f"Next: Pass id:{project.id}" in render(bare.value)


async def test_blocked_state_includes_quarantined_and_waiting_gate_tickets(
    async_session: AsyncSession,
) -> None:
    """`blocked` is wider than the status column: a gate waits on a person, and quarantine hides
    behind any status (decision 31). Narrowing it back to `status == 'blocked'` silently drops
    both from triage and from the projects list's counts."""
    project = await seed_project(async_session)
    escalated = await seed_ticket(async_session, project, status=TicketStatus.BLOCKED)
    gate = await seed_ticket(async_session, project, status=TicketStatus.WAITING_GATE)
    quarantined = await seed_ticket(async_session, project, status=TicketStatus.RUNNING)
    quarantined.quarantined_at = datetime.now(UTC)
    running = await seed_ticket(async_session, project, status=TicketStatus.RUNNING)
    closed = await seed_ticket(async_session, project, status=TicketStatus.BLOCKED)
    closed.closed_at = datetime.now(UTC)
    await async_session.flush()
    week_ago = datetime.now(UTC) - timedelta(days=7)

    rows, total = await select_tickets(
        async_session,
        organization_id=project.organization_id,
        project_ids=[project.id],
        state="blocked",
        closed_since=week_ago,
        limit=50,
    )

    assert {row.id: blocked_on(row) for row in rows} == {
        escalated.id: "escalated",
        gate.id: "gate",
        quarantined.id: "quarantined",
    }
    assert total == 3
    running_rows, _ = await select_tickets(
        async_session,
        organization_id=project.organization_id,
        project_ids=[project.id],
        state="running",
        closed_since=week_ago,
        limit=50,
    )
    assert [row.id for row in running_rows] == [running.id]


async def test_a_limited_list_still_reports_the_full_total(async_session: AsyncSession) -> None:
    """Tools set `truncated` from `total`; a total that counted only the page hides tickets."""
    project = await seed_project(async_session)
    for _ in range(2):
        await seed_ticket(async_session, project, status=TicketStatus.BLOCKED)
    await async_session.flush()

    rows, total = await select_tickets(
        async_session,
        organization_id=project.organization_id,
        project_ids=[project.id],
        state="blocked",
        closed_since=datetime.now(UTC) - timedelta(days=7),
        limit=1,
    )

    assert (len(rows), total) == (1, 2)


# --- ticket creation (spec §8 #9) -------------------------------------------------------------


@dataclass
class _FakeIssues:
    """A tracker over a list: it opens issues, and reads back one it opened. `lose_next_reply`
    raises after the issue exists, as a timeout after GitHub acted does; `drop_next_request`
    raises before it does. `calls` names every GitHub call, in order."""

    opened: list[IssueState] = field(default_factory=list)
    lose_next_reply: bool = False
    drop_next_request: bool = False
    calls: list[str] = field(default_factory=list)
    #: The repository each create asked for.
    created_in: list[str] = field(default_factory=list)
    #: The reference each call addressed, in the order of `calls`.
    refs: list[str] = field(default_factory=list)
    kind: str = "github"
    bot_login: str = "factorial-test[bot]"
    label_rule: LabelRule = field(default_factory=lambda: LabelRule(max_chars=50))

    def _called(self, call: str, ref: str) -> None:
        self.calls.append(call)
        self.refs.append(ref)

    async def assignable(self, ref: str, user: str) -> bool:
        self._called("assignable", ref)
        return True

    async def labels(self, ref: str) -> frozenset[str]:
        self._called("labels", ref)
        return frozenset({"factorial:new"})

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState:
        self._called("create", ref)
        self.created_in.append(ref)
        if self.drop_next_request:
            self.drop_next_request = False
            raise TimeoutError("the request never reached GitHub")
        issue = IssueState(
            key=str(len(self.opened) + 1),
            title=title,
            body=body,
            state="open",
            labels=frozenset(labels),
            assignees=tuple(assignees),
        )
        self.opened.append(issue)
        if self.lose_next_reply:
            self.lose_next_reply = False
            raise TimeoutError("the reply was lost after GitHub opened the issue")
        return issue

    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        self._called("find_marked", ref)
        line = marker_line(marker)
        return next(
            (issue for issue in self.opened if issue.body.rstrip().splitlines()[-1] == line),
            None,
        )

    def observe(self, ref: str, key: str) -> SourceTracker:
        issue = next(issue for issue in self.opened if issue.key == key)
        return SourceTracker(SnapshotState(repo=ref, issue_state=issue))


_ACTOR = Actor(by="dev@example.com", via=RequestedVia.MCP, mcp_token_id=None)


@dataclass(frozen=True)
class _Forge:
    """A code host nothing in a create reads but the predicates of its pending verdict."""

    kind: str
    bot_login: str = "factorial-test[bot]"

    def observe(self, repo: str) -> SourceForge:
        return SourceForge(SnapshotState(repo=repo, issue_state=_NO_ISSUE))


_NO_ISSUE = IssueState(key="0", title="", body="", state="open", labels=frozenset(), assignees=())


def _project_bindings(
    tracker: _FakeIssues, *, code_repo: str, tracker_ref: str, people: People = IDENTITY
) -> ProjectBindings:
    return ProjectBindings(
        Bindings(tracker, _Forge(tracker.kind)),  # type: ignore[arg-type]
        code_repo=code_repo,
        tracker_ref=tracker_ref,
        people=people,
    )


async def _intake_project(
    session: AsyncSession,
    *,
    kind: str = TicketSourceKind.GITHUB,
    external_ref: str | None = None,
) -> Project:
    """An active project whose default lane admits on `factorial:new` plus an assignee, from
    `external_ref` (its own repository unless named)."""
    project = await seed_project(session)
    project.active = True
    project.settings = {DEFAULT_KEY: "standard"}
    session.add(
        TicketSource(
            project_id=project.id, kind=kind, external_ref=external_ref or project.github_repo
        )
    )
    session.add(
        ProcessVersion(
            project_id=project.id,
            source_repo=project.github_repo,
            process_key="standard",
            content=_process("standard").model_dump(mode="json", by_alias=True),
            source_commit_sha="b" * 40,
        )
    )
    await session.flush()
    return project


async def _create(
    session: AsyncSession,
    issues: _FakeIssues,
    project: Project,
    *,
    key: str | None,
    body: str = "Make the build green.",
    people: People = IDENTITY,
) -> CreatedTicket:
    """A create through `issues`, addressed as `resolve_project_bindings` addresses it."""
    source = await session.scalar(select(TicketSource).where(TicketSource.project_id == project.id))
    return await create_ticket(
        session,
        _project_bindings(
            issues,
            code_repo=project.github_repo,
            tracker_ref=intake_repo(project, source),
            people=people,
        ),
        project,
        title="Fix the flaky build",
        body=body,
        assignee="operator",
        process=None,
        idempotency_key=key,
        actor=_ACTOR,
    )


async def test_a_retried_create_with_the_same_key_opens_no_second_issue(
    async_session: AsyncSession,
) -> None:
    """A client retries a call whose answer it never saw. A second issue is a second ticket: a
    second paid run of every agent and a second set of gates for one request."""
    project = await _intake_project(async_session)
    issues = _FakeIssues()

    first = await _create(async_session, issues, project, key="retry-1")
    second = await _create(async_session, issues, project, key="retry-1")

    assert len(issues.opened) == 1
    assert (second.key, second.replayed) == (first.key, True)


async def test_a_reply_lost_after_github_opened_the_issue_is_recovered_by_its_marker(
    async_session: AsyncSession,
) -> None:
    """The request is recorded before GitHub is asked, so a reply lost after GitHub acted leaves
    it unanswered. The retry must adopt that issue by its marker, not open another."""
    project = await _intake_project(async_session)
    issues = _FakeIssues(lose_next_reply=True)
    with pytest.raises(UpstreamFailed):
        await _create(async_session, issues, project, key="lost-1")
    await async_session.rollback()
    await async_session.refresh(project)

    again = await _create(async_session, issues, project, key="lost-1")

    assert len(issues.opened) == 1
    assert again.key == issues.opened[0].key
    answers = (
        await async_session.scalars(
            select(Event).where(
                Event.project_id == project.id, Event.type == EventType.ISSUE_CREATED
            )
        )
    ).all()
    assert [answer.details["recovered"] for answer in answers] == [True]


@dataclass
class _Refusing(_FakeIssues):
    """A tracker that refuses to open the issue with `refusal`."""

    refusal: Exception = field(default_factory=lambda: RuntimeError("no refusal given"))

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState:
        self._called("create", ref)
        raise self.refusal


def _github_refused(body: dict[str, Any]) -> RequestFailed:
    request = httpx.Request("POST", "https://api.github.com/repos/acme/app/issues")
    return RequestFailed(Response(httpx.Response(422, json=body, request=request), dict))


@pytest.mark.parametrize(
    ("kind", "refusal", "says"),
    [
        (
            TicketSourceKind.GITHUB,
            _github_refused(
                {"message": "Validation Failed", "errors": [{"code": "invalid", "field": "x"}]}
            ),
            "GitHub refused to open the issue: Validation Failed; invalid.",
        ),
        (
            TicketSourceKind.GITLAB,
            GitLabError(
                'GitLab POST /projects/acme%2Fapp/issues failed: 422 {"message":"bad label"}',
                status_code=422,
            ),
            "GitLab refused to open the issue: GitLab POST /projects/acme%2Fapp/issues failed: "
            '422 {"message":"bad label"}.',
        ),
    ],
    ids=["github", "gitlab"],
)
async def test_a_hosts_refusal_to_open_the_issue_is_said_in_its_own_words(
    async_session: AsyncSession, kind: str, refusal: Exception, says: str
) -> None:
    """The sentence a code-host tracker's refusal always gave: the host's name, then its own
    words for why."""
    project = await _intake_project(async_session, kind=kind)
    tracker = _Refusing(kind=kind, refusal=refusal)

    with pytest.raises(UpstreamFailed) as refused:
        await _create(async_session, tracker, project, key=None)

    assert tracker.calls == ["labels", "assignable", "create"]
    assert refused.value.message == says


@dataclass
class _NobodyAssignable(_FakeIssues):
    """The host knows no one: it refuses every login, and keeps each one it was asked about."""

    asked: list[str] = field(default_factory=list)

    async def assignable(self, ref: str, user: str) -> bool:
        self.asked.append(user)
        return False


def _tools_bind(monkeypatch: pytest.MonkeyPatch, tracker: _FakeIssues) -> None:
    """The MCP tools bind every project to `tracker`, beside a code host of its kind."""

    def registries(_github: object, *, gitlab: object = None) -> Any:
        async def tracked(_session: object, _project: Project) -> _FakeIssues:
            return tracker

        async def forge(_session: object, _project: Project) -> _Forge:
            return _Forge(tracker.kind)

        return {tracker.kind: tracked}, {tracker.kind: forge}

    monkeypatch.setattr(context, "host_registries", registries)


async def _refused_on_gitlab(
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    issues: _FakeIssues,
    assignee: str,
) -> str:
    """What `factorial_ticket_create` answers for `assignee` on a GitLab project whose tracker
    is `issues`: a refusal."""
    _tools_bind(monkeypatch, issues)
    return await _create_refused(maker, kind=TicketSourceKind.GITLAB, assignee=assignee)


async def _create_refused(
    maker: async_sessionmaker[AsyncSession], *, kind: str, assignee: str
) -> str:
    """What `factorial_ticket_create` answers for `assignee` on a project whose ticket source is
    of `kind`: a refusal."""
    async with maker() as session:
        _, token = await seed_mcp_token(session, access=McpAccess.WRITE)
        project = await _intake_project(session, kind=kind)
        name = project.name
        await session.commit()
    settings = mcp_settings()
    app = create_app(mcp=mcp_deps_for(settings, maker))
    app.dependency_overrides[settings_dependency] = lambda: settings
    async with mcp_client(app, token) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(
                "factorial_ticket_create",
                {"project": name, "title": "Fix the flaky build", "assignee": assignee},
            )
    return str(refused.value)


@pytest.mark.parametrize("login", ["jane.doe", "jane_doe", "j" * 255, "a"])
async def test_the_create_tool_asks_the_host_about_a_gitlab_username(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    """A GitLab username takes `.` and `_` and runs to 255 characters, which no GitHub login
    does. The tool's pattern keeps out only what is a login on neither host; whether the person
    can be assigned is the host's answer."""
    issues = _NobodyAssignable(kind="gitlab")

    refusal = await _refused_on_gitlab(maker, monkeypatch, issues, login)

    assert issues.asked == [login], refusal
    assert f"{login} cannot be assigned issues" in refusal


@pytest.mark.parametrize(
    "login", ["-jane", ".jane", "_jane", "jane doe", "jane/doe", "jane\ndoe", "j" * 256, ""]
)
async def test_the_create_tool_refuses_what_is_a_login_on_neither_host(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    issues = _NobodyAssignable(kind="gitlab")

    refusal = await _refused_on_gitlab(maker, monkeypatch, issues, login)

    assert issues.asked == []
    assert "assignee" in refusal


async def test_the_create_tool_never_says_github_for_a_tracker_that_is_not_installed(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A `nosuch` ticket source written before trackers registered themselves has no bindings.
    The refusal names the missing tracker: the project may well have a GitHub connection."""
    refusal = await _create_refused(maker, kind="nosuch", assignee="operator")

    assert "No tracker named nosuch is installed." in refusal
    assert "GitHub" not in refusal


async def test_a_tool_context_that_may_not_write_refuses_a_create_before_any_call(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The assistant's deps refuse a write themselves, so its read-only credentials are a
    backstop and not the only guard: no tracker call is made and no request is recorded."""
    project = await _intake_project(async_session)
    tracker = _FakeIssues()
    _tools_bind(monkeypatch, tracker)
    tools = ToolContext(
        session=async_session,
        settings=mcp_settings(),
        deps=McpDeps(writes=False),
        organization_id=project.organization_id,
    )

    with pytest.raises(Unavailable):
        await run_ticket_create(
            tools,
            _ACTOR,
            project=project.name,
            title="Fix the flaky build",
            assignee="operator",
            body="",
            process=None,
            idempotency_key=None,
        )

    assert tracker.calls == []
    requests = await async_session.scalars(
        select(Event).where(
            Event.project_id == project.id, Event.type == EventType.ISSUE_CREATE_REQUESTED
        )
    )
    assert requests.all() == []


async def test_create_ticket_opens_the_issue_through_the_projects_tracker(
    async_session: AsyncSession,
) -> None:
    """Every call a create makes, the recovery of a lost reply included, goes to the project's
    tracker at the ticket source's reference: the issue never opens in the code repository, and
    a retry looks for it where it opened."""
    intake = f"acme/issues-{uuid4().hex[:12]}"
    project = await _intake_project(async_session, external_ref=intake)
    tracker = _FakeIssues(lose_next_reply=True)
    bindings = _project_bindings(tracker, code_repo=project.github_repo, tracker_ref=intake)

    async def create() -> CreatedTicket:
        return await create_ticket(
            async_session,
            bindings,
            project,
            title="t",
            body="b",
            assignee="ann",
            process=None,
            idempotency_key="through-1",
            actor=_ACTOR,
        )

    with pytest.raises(UpstreamFailed):
        await create()
    await async_session.rollback()
    await async_session.refresh(project)
    created = await create()

    assert tracker.calls == ["labels", "assignable", "create", "find_marked"]
    assert set(tracker.refs) == {intake}
    assert (created.repo, created.key) == (intake, "1")


async def test_a_create_opens_the_issue_where_the_project_keeps_its_tickets(
    async_session: AsyncSession,
) -> None:
    """A ticket source that names another repository is where the issue opens and where its
    link points, as reconcile reads the ticket there too."""
    intake = f"acme/issues-{uuid4().hex[:12]}"
    project = await _intake_project(async_session, external_ref=intake)
    issues = _FakeIssues()

    created = await _create(async_session, issues, project, key=None)

    assert issues.created_in == [intake]
    assert (created.repo, created.url) == (
        intake,
        f"https://github.com/{intake}/issues/{created.key}",
    )


async def test_a_tracker_without_links_reports_its_opened_issue_without_a_url(
    async_session: AsyncSession,
) -> None:
    """A registered tracker need not give links. Its issue is open by the time the link is
    built, so a failure then would send a caller without a key to retry into a second issue."""
    linkless = TrackerEntry(
        kind="linkless",
        name="Linkless",
        keys=NUMERIC_KEYS,
        code_host=False,
        connection="linkless",
        build=lambda _connection: None,  # type: ignore[arg-type,return-value]
        failure=lambda _exc: None,
    )
    tracker = _FakeIssues(kind="linkless")
    with registered(linkless):
        project = await _intake_project(async_session, kind="linkless", external_ref="LINK")

        created = await _create(async_session, tracker, project, key=None)

    assert tracker.created_in == ["LINK"]
    assert (created.key, created.url) == ("1", None)


#: A tracker that does not host code, so the names a process gives are translated for it.
_ELSEWHERE = TrackerEntry(
    kind="elsewhere",
    name="Elsewhere",
    keys=NUMERIC_KEYS,
    code_host=False,
    connection="elsewhere",
    build=lambda _connection: None,  # type: ignore[arg-type,return-value]
    failure=lambda _exc: None,
)


@dataclass
class _AskedAbout(_FakeIssues):
    """A tracker that can assign anyone, and keeps each user it was asked about."""

    asked: list[str] = field(default_factory=list)

    async def assignable(self, ref: str, user: str) -> bool:
        self.asked.append(user)
        return await super().assignable(ref, user)


async def test_a_create_assigns_the_tracker_user_the_login_maps_to(
    async_session: AsyncSession,
) -> None:
    """The assignee is a code-host login, as every name in a process file is. A tracker on
    another host is asked about the user it maps to and assigns that user; the request and the
    answer keep the login."""
    tracker = _AskedAbout(kind=_ELSEWHERE.kind)
    with registered(_ELSEWHERE):
        project = await _intake_project(async_session, kind=_ELSEWHERE.kind, external_ref="ELSE")
        project.settings = {**project.settings, "tracker_users": {"Operator": "acc-op"}}
        people = people_of(project, _ELSEWHERE.kind)

        created = await _create(async_session, tracker, project, key=None, people=people)

    assert tracker.asked == ["acc-op"]
    assert tracker.opened[0].assignees == ("acc-op",)
    assert created.assignee == "operator"


@dataclass
class _DefinesOnUse(_AskedAbout):
    """A tracker that defines a label the first time a ticket carries it, and so has none."""

    label_rule: LabelRule = field(
        default_factory=lambda: LabelRule(
            max_chars=255, forbidden=frozenset(" "), defined_on_use=True
        )
    )

    async def labels(self, ref: str) -> frozenset[str]:
        self._called("labels", ref)
        return frozenset()


async def test_ticket_creation_does_not_ask_for_defined_labels(
    async_session: AsyncSession,
) -> None:
    tracker = _DefinesOnUse(kind=_ELSEWHERE.kind)
    with registered(_ELSEWHERE):
        project = await _intake_project(async_session, kind=_ELSEWHERE.kind, external_ref="ELSE")
        project.settings = {**project.settings, "tracker_users": {"Operator": "acc-op"}}
        people = people_of(project, _ELSEWHERE.kind)

        await _create(async_session, tracker, project, key=None, people=people)

    assert "labels" not in tracker.calls
    assert "factorial:new" in tracker.opened[0].labels


async def test_a_login_with_no_tracker_user_opens_nothing(async_session: AsyncSession) -> None:
    """Assigning the login itself on another host would give the ticket, and its gates, to
    whoever holds that name there."""
    tracker = _AskedAbout(kind=_ELSEWHERE.kind)
    with registered(_ELSEWHERE):
        project = await _intake_project(async_session, kind=_ELSEWHERE.kind, external_ref="ELSE")
        people = people_of(project, _ELSEWHERE.kind)

        with pytest.raises(Invalid) as refused:
            await _create(async_session, tracker, project, key=None, people=people)

    assert refused.value.message == "operator has no tracker user in this project."
    assert tracker.calls == []
    requests = await async_session.scalars(
        select(Event).where(
            Event.project_id == project.id, Event.type == EventType.ISSUE_CREATE_REQUESTED
        )
    )
    assert requests.all() == []


async def test_a_tracker_that_hosts_the_code_assigns_the_login_whatever_the_map(
    async_session: AsyncSession,
) -> None:
    tracker = _AskedAbout()
    project = await _intake_project(async_session)
    project.settings = {**project.settings, "tracker_users": {"operator": "acc-op"}}

    await _create(
        async_session, tracker, project, key=None, people=people_of(project, tracker.kind)
    )

    assert tracker.asked == ["operator"]
    assert tracker.opened[0].assignees == ("operator",)


async def test_no_tracker_is_unavailable_with_its_next_step(
    async_session: AsyncSession,
) -> None:
    """An unconfigured App is a 503 that tells a human what to set, never a 500."""
    project = await _intake_project(async_session)

    with pytest.raises(Unavailable) as refused:
        await create_ticket(
            async_session,
            None,
            project,
            title="Fix the flaky build",
            body="",
            assignee="operator",
            process=None,
            idempotency_key=None,
            actor=_ACTOR,
        )

    assert refused.value.message.startswith("This project has no GitHub connection")
    assert "Git source" in refused.value.message


async def test_a_marker_in_the_callers_text_is_refused(async_session: AsyncSession) -> None:
    """Recovery adopts an issue whose body ends with a request's marker. A caller who could
    write one could have a later recovery adopt an issue they chose."""
    project = await _intake_project(async_session)
    issues = _FakeIssues()

    with pytest.raises(Invalid):
        await _create(
            async_session,
            issues,
            project,
            key=None,
            body="Fix it.\n<!-- factorial-request:1:0123456789abcdef -->",
        )

    assert issues.opened == []


async def test_a_key_reused_for_different_arguments_is_refused(
    async_session: AsyncSession,
) -> None:
    """Replaying the first issue would tell the caller their second ticket exists when it does
    not."""
    project = await _intake_project(async_session)
    issues = _FakeIssues()
    await _create(async_session, issues, project, key="reuse-1")

    with pytest.raises(Invalid, match="different arguments"):
        await _create(async_session, issues, project, key="reuse-1", body="A different ask.")

    assert len(issues.opened) == 1


async def test_a_paused_project_refuses_before_github_is_asked(
    async_session: AsyncSession,
) -> None:
    """An issue opened on a paused project waits for ever, and the caller is told nothing."""
    project = await _intake_project(async_session)
    project.active = False
    await async_session.flush()
    issues = _FakeIssues()

    with pytest.raises(Conflict, match="paused"):
        await _create(async_session, issues, project, key=None)

    assert issues.calls == []


async def test_a_keyed_retry_on_a_since_paused_project_opens_nothing(
    async_session: AsyncSession,
) -> None:
    """A retry finds its request recorded and skips the preflight. With no issue to recover, it
    would otherwise open one on a project paused since the first call, which waits for ever."""
    project = await _intake_project(async_session)
    issues = _FakeIssues(drop_next_request=True)
    with pytest.raises(UpstreamFailed):
        await _create(async_session, issues, project, key="paused-1")
    await async_session.rollback()
    await async_session.refresh(project)
    project.active = False
    await async_session.flush()
    issues.calls.clear()

    with pytest.raises(Conflict, match="paused"):
        await _create(async_session, issues, project, key="paused-1")

    assert "create" not in issues.calls
    assert issues.opened == []


async def test_a_lost_reply_is_recovered_after_the_issue_was_retitled_and_reassigned(
    async_session: AsyncSession,
) -> None:
    """The projector replaces assignees and anyone may retitle the issue before the retry. Only
    the marker proves the issue is the request's; judging it by anything else opens a second."""
    project = await _intake_project(async_session)
    issues = _FakeIssues(lose_next_reply=True)
    with pytest.raises(UpstreamFailed):
        await _create(async_session, issues, project, key="moved-1")
    await async_session.rollback()
    await async_session.refresh(project)
    issues.opened[0] = replace(
        issues.opened[0], title="Fix the flaky build (triaged)", assignees=("reviewer-1",)
    )

    again = await _create(async_session, issues, project, key="moved-1")

    assert len(issues.opened) == 1
    assert again.key == issues.opened[0].key


async def test_a_replay_reads_an_answer_recorded_before_keys_were_text(
    async_session: AsyncSession,
) -> None:
    """An `issue_created` event written before the key was text has a `number` and no key. A
    retry with the same idempotency key must still report that ticket."""
    project = await _intake_project(async_session)
    who: dict[str, Any] = Actor(by="dev@example.com", via=RequestedVia.MCP).fields()
    request = await append(
        async_session,
        type=EventType.ISSUE_CREATE_REQUESTED,
        project_id=project.id,
        **who,
        repo=project.github_repo,
        process="standard",
        labels=[],
        assignee="operator",
        args_digest=_args_digest(
            title="Fix the flaky build",
            body="Make the build green.",
            assignee="operator",
            process=None,
        ),
        idempotency_key="k1",
    )
    await append(
        async_session,
        type=EventType.ISSUE_CREATED,
        project_id=project.id,
        request_id=request.id,
        repo=project.github_repo,
        number=17,
        labels=[],
        assignees=["operator"],
        recovered=False,
    )

    created = await _create(async_session, _FakeIssues(), project, key="k1")

    assert (created.key, created.replayed) == ("17", True)


async def test_a_ref_that_is_not_the_canonical_spelling_of_one_issue_is_refused(
    async_session: AsyncSession,
) -> None:
    """`#012`, `#0` and a 13-digit number once resolved by `int()`. Each now names no issue, so
    none can read as another ticket."""
    project = await seed_project(async_session)
    ours = await default_organization_id(async_session)

    repo = project.github_repo
    for ref in ("#012", f"{repo}#012", f"{repo}##12", "#0", "1" * 13, f"{repo}#PROJ-1"):
        with pytest.raises(Invalid, match="can't read the ticket ref"):
            await resolve_issue(async_session, ours, ref, project.name)

    named = await resolve_issue(async_session, ours, f"{project.github_repo}#12", None)
    assert named.key == "12"


async def test_a_gitlab_ref_in_a_subgroup_reads_back(async_session: AsyncSession) -> None:
    """A GitLab project may sit in a subgroup, so the reference in its ref has more than one
    slash. The ref an output gave names that ticket again."""
    # One no other project reads from: the test database is never truncated.
    where = f"grp/sub/app-{uuid4().hex[:8]}"
    project = await seed_project(async_session)
    async_session.add(
        TicketSource(project_id=project.id, kind=TicketSourceKind.GITLAB, external_ref=where)
    )
    await async_session.flush()
    ticket = await seed_ticket(async_session, project, external_key="12")
    ours = await default_organization_id(async_session)

    named = await resolve_ticket(async_session, ours, spell_ref(where, "12"), None)

    assert spell_ref(where, "12") == f"{where}#12"
    assert named.id == ticket.id


async def test_a_ref_whose_reference_no_project_reads_is_not_found(
    async_session: AsyncSession,
) -> None:
    """`foo` is as good a reference as another tracker's project key, so the ref reads, and
    names no ticket: no project of the organization reads tickets from it."""
    ours = await default_organization_id(async_session)

    with pytest.raises(NotFound, match="No project reads tickets from foo"):
        await resolve_issue(async_session, ours, "foo#12", None)


class _AnyCase:
    """The reference tracker's keys, read in any case and spelled upper case: a tracker that
    forgives a key someone typed."""

    def parse(self, text: str) -> str | None:
        return REFERENCE_KEYS.parse(text.upper())

    def in_branch(self, branch: str) -> str | None:
        return REFERENCE_KEYS.in_branch(branch)

    def in_source(self, key: str, ref: str) -> bool:
        return REFERENCE_KEYS.in_source(key, ref)

    def display(self, key: str) -> str:
        return key

    def pr_reference(self, key: str) -> PrReference:
        return REFERENCE_KEYS.pr_reference(key)


async def test_a_ref_carries_the_key_as_its_tracker_spells_it(
    async_session: AsyncSession,
) -> None:
    """A tracker may read a typed key in another spelling, as a key with a project. A ref is one
    an output gave, so another spelling of its key is refused, never read as the ticket."""
    # One no other project reads from: the test database is never truncated.
    ref = f"R{uuid4().hex[:8].upper()}"
    with registered(replace(reference_entry(ReferenceTracker()), keys=_AnyCase())):
        project = await seed_project(async_session)
        async_session.add(
            TicketSource(project_id=project.id, kind=REFERENCE_KIND, external_ref=ref)
        )
        await async_session.flush()
        ours = await default_organization_id(async_session)

        exact = await resolve_issue(async_session, ours, f"{ref}#{ref}-12", None)
        typed = await resolve_issue(async_session, ours, f"{ref.lower()}-12", project.name)
        with pytest.raises(Invalid, match="can't read the ticket ref"):
            await resolve_issue(async_session, ours, f"{ref}#{ref.lower()}-12", None)

    assert (exact.project.id, exact.repo, exact.key) == (project.id, ref, f"{ref}-12")
    assert typed.key == f"{ref}-12"


async def test_the_create_tool_reports_the_key_and_the_number_it_is_when_it_is_one(
    async_session: AsyncSession,
) -> None:
    project = await _intake_project(async_session)
    created = await _create(async_session, _FakeIssues(), project, key=None)

    number = int(created.key)
    out = _created_out(created)
    assert (out.ref, out.key, out.number) == (
        f"{project.github_repo}#{number}",
        created.key,
        number,
    )
    assert out.pending is not None
    assert (out.pending.key, out.pending.number) == (created.key, number)

    odd = _created_out(dataclasses.replace(created, key="PROJ-9"))
    assert (odd.key, odd.number) == ("PROJ-9", None)
    assert odd.pending is not None and odd.pending.number is None
