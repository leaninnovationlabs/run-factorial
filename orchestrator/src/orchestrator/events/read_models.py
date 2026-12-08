"""Read models over the log and the state tables (design.md §5).

Per-ticket board, timeline and park queries, plus the clauses `overview` (the factory board) and
`analytics` (the project dashboard and projects page) build on: `is_one_of`, `latest_run`,
`blocked_clause`, `_run_tokens`.

Dashboard, audit trail and cost-per-issue are queries, never separately maintained state
(design.md §2.7) — nothing here writes.

Every query is shaped to the indexes that already exist: `event_ticket_idx (ticket_id, id)`,
`event_project_idx (project_id, id)`, `ticket_project_status_idx (project_id, status)`, and the
partial `event_closure_idx (project_id, created_at)` over `ticket_done` / `ticket_exited`. A new
query that needs a new index needs a migration first.

Rows come back as frozen dataclasses: the API layer owns its own Pydantic response models, and a
tuple would leak column order into every caller.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import (
    ColumnElement,
    Numeric,
    Select,
    and_,
    bindparam,
    case,
    cast,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import (
    CostSource,
    Event,
    ProcessVersion,
    Project,
    Runtime,
    RuntimeType,
    StepRun,
    StepRunStatus,
    Ticket,
    TicketStatus,
    current_runs,
)
from orchestrator.events.types import EventType
from runtime import ParkReason

__all__ = [
    "NEXT_ACTION",
    "BlockedOn",
    "BoardCell",
    "EventRow",
    "InFlightRun",
    "LatestPark",
    "ProjectSpend",
    "RunHistoryRow",
    "TicketCost",
    "TicketRow",
    "TicketState",
    "TimelineEntry",
    "blocked_clause",
    "blocked_on",
    "cost_per_ticket",
    "in_flight_runs",
    "is_one_of",
    "latest_park",
    "latest_run",
    "latest_run_event",
    "park_reason",
    "parked_at_prompt",
    "pipeline_board",
    "project_spend",
    "project_tickets",
    "recent_events",
    "select_tickets",
    "step_run_history",
    "ticket_park_reason",
    "ticket_row",
    "ticket_timeline",
]


#: `step_run` states that mean "the orchestrator or a human still owes this ticket something":
#: an agent container is up (working, or idle at its prompt), or a gate is waiting on a review.
IN_FLIGHT_STATUSES: tuple[str, ...] = (
    StepRunStatus.RUNNING,
    StepRunStatus.IDLE,
    StepRunStatus.WAITING,
)


@dataclass(frozen=True, slots=True)
class TimelineEntry:
    """One line of the per-ticket audit trail. `id` is the log's total order and the only stable
    identity a client has for an entry."""

    id: int
    type: str
    details: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class BoardCell:
    """One `(step, status)` bucket of the pipeline board, with how many tickets sit in it."""

    current_step: str
    status: str
    count: int


@dataclass(frozen=True, slots=True)
class TicketCost:
    """Spend for one ticket. Usage belongs to the run, so this sums `step_run` (data-model.md)."""

    ticket_id: int
    external_key: str
    cost_usd: Decimal
    tokens: int


@dataclass(frozen=True, slots=True)
class InFlightRun:
    """A step run that has not reached a terminal state, with the ticket it belongs to."""

    step_run_id: int
    ticket_id: int
    external_key: str
    step_name: str
    kind: str
    attempt: int
    status: str
    runtime_run_id: str | None
    started_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TicketRow:
    """One line of the project's ticket table.

    `current_step` + `status` is the pipeline position (data-model.md); the issue's labels are a
    projection of it. `attempts` counts `step_run` rows across all steps — the cheapest signal
    that something is retrying.
    """

    id: int
    project_id: int
    external_key: str
    #: The issue title as the last tick observed it, or None for a ticket never observed since
    #: revision 0005 — the table falls back to the number rather than printing a blank.
    title: str | None
    current_step: str
    status: str
    #: Status of the highest attempt at `current_step`, or None when it has none — see
    #: `_latest_run_status`. `status` alone cannot tell an interrupt from an escalation.
    latest_run_status: str | None
    #: Why that run is parked, while it is — see `_park_reason`.
    park_reason: str | None
    owner_at_admission: str
    process_version_id: int
    #: Which lane this ticket runs, from the snapshot it pinned. The table badges it: with
    #: several processes per project, a step name no longer says which process it belongs to.
    process_key: str
    attempts: int
    #: Attempt number at `current_step`, counted from the ticket's last restart, or None before
    #: its first run there — see `_current_attempt`. Over 1 is a retry, which `attempts` cannot
    #: say: it is over 1 for every ticket that has merely advanced a step.
    attempt: int | None
    #: Usage summed over the ticket's attempts — the per-attempt figures `step_run` carries, added
    #: up. Zero for a ticket that has not run, never None: the row draws a figure either way, and
    #: "nothing spent" is what a reader wants to see rather than a gap.
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    #: Whether any part of `cost_usd` is a list-price estimate (`StepRun.cost_source`). Carried
    #: with every sum, because one estimated attempt makes the ticket's total an estimate.
    cost_estimated: bool
    admitted_at: datetime
    closed_at: datetime | None
    #: Non-None means the loop has stopped leasing this ticket (decision 31); see
    #: `Ticket.quarantined_at`.
    quarantined_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class EventRow:
    """One row of the audit feed. `id` is the cursor — see `recent_events`."""

    id: int
    type: str
    ticket_id: int | None
    step_run_id: int | None
    details: dict[str, Any]
    created_at: datetime


def _details(value: Any) -> dict[str, Any]:
    """JSONB comes back as whatever was stored; the column defaults to `{}` but is not typed."""
    return value if isinstance(value, dict) else {}


async def ticket_timeline(
    session: AsyncSession, ticket_id: int, *, limit: int | None = None
) -> list[TimelineEntry]:
    """The lifecycle of one ticket, in log order — or its newest `limit` events, still in log
    order.

    Ordered by `id`, not `created_at`: identity is the total order, and two events written in the
    same transaction share a `now()`. A limit reads newest first on `event_ticket_idx
    (ticket_id, id)`, so a long-lived ticket costs `limit` rows rather than its whole history.
    """
    stmt = select(Event.id, Event.type, Event.details, Event.created_at).where(
        Event.ticket_id == ticket_id
    )
    if limit is None:
        rows = list((await session.execute(stmt.order_by(Event.id))).all())
    else:
        newest = (await session.execute(stmt.order_by(Event.id.desc()).limit(limit))).all()
        rows = list(reversed(newest))
    return [
        TimelineEntry(id=int(r[0]), type=r[1], details=_details(r[2]), created_at=r[3])
        for r in rows
    ]


async def pipeline_board(session: AsyncSession, project_id: int) -> list[BoardCell]:
    """Tickets by `(current_step, status)`, open ones only — the dashboard's board.

    `closed_at IS NULL` rather than `status <> 'done'`: `closed_at` is the business fact that a
    ticket left the pipeline (data-model.md), and a blocked-then-closed ticket must not reappear.
    """
    count = func.count().label("count")
    stmt = (
        select(Ticket.current_step, Ticket.status, count)
        .where(Ticket.project_id == project_id, Ticket.closed_at.is_(None))
        .group_by(Ticket.current_step, Ticket.status)
        .order_by(Ticket.current_step, Ticket.status)
    )
    rows = (await session.execute(stmt)).all()
    return [BoardCell(current_step=r[0], status=r[1], count=int(r[2])) for r in rows]


def is_one_of(types: Sequence[EventType]) -> ColumnElement[bool]:
    """`event.type IN (...)` written as literals, so the planner can prove a lifecycle's partial
    index (revision 0021) answers it, as it cannot for bound parameters in a generic plan."""
    return Event.type.in_(
        bindparam(
            "event_types",
            [str(kind) for kind in types],
            expanding=True,
            literal_execute=True,
            unique=True,
        )
    )


def latest_run_event(
    ticket_id: int, step_run_id: int, types: Sequence[str], *columns: Any
) -> Select[Any]:
    """The newest event of `types` on one run. The ticket filter is for `event_ticket_idx`; the run
    is what selects."""
    return (
        select(*columns)
        .where(
            Event.ticket_id == ticket_id,
            Event.step_run_id == step_run_id,
            Event.type.in_([str(t) for t in types]),
        )
        .order_by(Event.id.desc())
        .limit(1)
    )


def _ticket_runs() -> Any:
    return (
        select(func.count())
        .select_from(StepRun)
        .where(StepRun.ticket_id == Ticket.id)
        .scalar_subquery()
    )


def latest_run(column: Any) -> Any:
    """`column` of the highest-numbered current attempt at the ticket's current step: one of its
    current generation that no redo set aside (decisions 67, 76).

    Correlated to `ticket` explicitly: auto-correlation reaches only the enclosing SELECT, and
    nested inside `_park_reason` this would otherwise scan a fresh `ticket` of its own."""
    return (
        select(column)
        .where(
            StepRun.ticket_id == Ticket.id,
            current_runs(Ticket.generation),
            StepRun.step_name == Ticket.current_step,
        )
        .order_by(StepRun.attempt.desc())
        .limit(1)
        .correlate(Ticket)
        .scalar_subquery()
    )


def _latest_run_status() -> Any:
    """The status of the highest-numbered attempt at the ticket's current step, or NULL.

    A correlated subquery, like the `attempts` and `attempt` counts beside it, so a ticket with no
    runs still appears in its own row rather than being joined away.

    It exists because `ticket.status` is coarser than what a reader has to be told. Three unrelated
    endings park a ticket as `blocked` — a run a human interrupted (`worker/agent_steps.py`), a gate
    rejected with no `onReject` to loop back to (`worker/gates.py`), and a step that exhausted its
    retries (`worker/failures.py`) — and only the run says which. Deliberately not a fifth
    `TicketStatus`: `blocked` is the state machine's own word, and `worker/reconcile.py` releases
    both kinds of parking through the one branch (decision 26). This is the same fact
    `_resume_parked` reads to tell a resume from an unblock, published for the UI.
    """
    return latest_run(StepRun.status).label("latest_run_status")


#: Loop parks that may catch a session mid-turn.
_PROMPT_OR_TURN: Final = frozenset({ParkReason.CEILING, ParkReason.ROLLOVER})


def park_reason(event_type: str, details: Mapping[str, Any]) -> str:
    """Why a parking event parked its run: `user` for a person's `agent_interrupted`, else the
    `agent_parked`'s reason, `idle` when it names none."""
    if event_type == EventType.AGENT_INTERRUPTED:
        return ParkReason.USER.value
    return str(details.get("reason") or ParkReason.IDLE.value)


def parked_at_prompt(reason: str, at_prompt: bool) -> bool:
    """Did the loop park the session at its prompt? Idle, or a ceiling or rollover that found it
    there. Never a person's stop, nor a park taken mid-turn, where a PR can be open with CI green
    and half the turn undone. The parks a re-check may accept and an approval may land on."""
    return reason == ParkReason.IDLE or (reason in _PROMPT_OR_TURN and at_prompt)


@dataclass(frozen=True, slots=True)
class LatestPark:
    """A run's latest parking event: a person's `agent_interrupted` or the loop's `agent_parked`."""

    id: int
    #: `park_reason`.
    reason: str
    #: The session sat at its prompt, not mid-turn, when the loop parked it.
    at_prompt: bool
    created_at: datetime


async def latest_park(session: AsyncSession, ticket_id: int, run_id: int) -> LatestPark | None:
    """What parked the run last, or None when nothing has."""
    row = (
        await session.execute(
            latest_run_event(
                ticket_id,
                run_id,
                (EventType.AGENT_INTERRUPTED, EventType.AGENT_PARKED),
                Event.id,
                Event.type,
                Event.details,
                Event.created_at,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    return LatestPark(
        id=row.id,
        reason=park_reason(row.type, row.details),
        at_prompt=row.details.get("at_prompt") is True,
        created_at=row.created_at,
    )


def _park_reason() -> Any:
    """Why the latest run at the current step was last parked, while it is still parked (ticket
    `blocked`, run `interrupted`): an `agent_parked`'s `reason` (`idle`, `exited`, `rollover`,
    `ceiling`), `user` for a human's `agent_interrupted`, or NULL.

    An idle park (decision 56) and a human's stop both leave the run `interrupted` and the ticket
    `blocked`, but the first is waiting on a human and the second was stopped by one.
    `worker/interrupts.py::_latest_park` reads the same event to choose the label it re-parks under.

    Behind a CASE, which Postgres evaluates lazily, so only a parked ticket pays for the scan — of
    its own events, newest first, on `event_ticket_idx` — and a park the run has since moved on
    from reads NULL.
    """
    park = (
        select(
            case(
                (Event.type == EventType.AGENT_INTERRUPTED, literal(ParkReason.USER.value)),
                else_=Event.details["reason"].astext,
            )
        )
        .where(
            Event.ticket_id == Ticket.id,
            Event.step_run_id == latest_run(StepRun.id),
            Event.type.in_([EventType.AGENT_INTERRUPTED, EventType.AGENT_PARKED]),
        )
        .order_by(Event.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    parked = and_(
        Ticket.status == TicketStatus.BLOCKED,
        latest_run(StepRun.status) == StepRunStatus.INTERRUPTED,
    )
    return case((parked, park)).label("park_reason")


async def ticket_park_reason(session: AsyncSession, ticket_id: int) -> str | None:
    """`_park_reason` for one ticket, for the ticket page's header."""
    return (await session.execute(select(_park_reason()).where(Ticket.id == ticket_id))).scalar()


async def ticket_row(session: AsyncSession, ticket_id: int) -> TicketRow:
    """One ticket's row of the ticket table, for a caller that holds a single ticket."""
    row = (await session.execute(_ticket_rows_stmt().where(Ticket.id == ticket_id))).one()
    return _ticket_row(row)


def _ticket_estimated() -> Any:
    """Whether any of a ticket's attempts was priced rather than measured, correlated like
    `_ticket_sum`. False, not NULL, for a ticket with no runs — nothing there is an estimate."""
    return (
        select(func.coalesce(func.bool_or(StepRun.cost_source == CostSource.ESTIMATED), False))
        .where(StepRun.ticket_id == Ticket.id)
        .scalar_subquery()
    )


def _ticket_sum(column: Any) -> Any:
    """One `step_run` column summed over a ticket's attempts, correlated to the row being built.

    Coalesced twice over: the SUM is NULL for a ticket with no runs at all, and the columns
    themselves are NULL on a gate or an action, which reports no usage. Both mean the same thing
    here — nothing was spent — so both come back as zero rather than as a gap the caller has to
    decide about a second time.
    """
    return (
        select(func.coalesce(func.sum(func.coalesce(column, 0)), 0))
        .where(StepRun.ticket_id == Ticket.id)
        .scalar_subquery()
    )


def _current_attempt() -> Any:
    """The attempts at the ticket's current step since its last restart or redo, NULL before the
    first: attempt numbers keep counting across both. The board and the ticket list read the one
    subquery, so a ticket is Retrying on both or on neither."""
    return (
        select(func.nullif(func.count(StepRun.id), 0))
        .where(
            StepRun.ticket_id == Ticket.id,
            StepRun.step_name == Ticket.current_step,
            current_runs(Ticket.generation),
        )
        .scalar_subquery()
    )


def _ticket_rows_stmt() -> Select[Any]:
    """The ticket table's columns, unfiltered and unordered. `project_tickets` and
    `select_tickets` narrow this one statement, so a ticket list and the dashboard's table cannot
    drift apart.

    `attempts` comes from a correlated subquery rather than a join + GROUP BY so that a ticket
    with no runs yet still appears, with 0. The spend figures beside it are the same shape for the
    same reason — a join would drop an admitted ticket out of its own table.
    """
    stmt: Select[Any] = select(
        Ticket.id,
        Ticket.project_id,
        Ticket.external_key,
        Ticket.title,
        Ticket.current_step,
        Ticket.status,
        _latest_run_status(),
        _park_reason(),
        Ticket.owner_at_admission,
        Ticket.process_version_id,
        ProcessVersion.process_key,
        _ticket_runs().label("attempts"),
        _ticket_sum(StepRun.input_tokens).label("input_tokens"),
        _ticket_sum(StepRun.output_tokens).label("output_tokens"),
        _ticket_sum(StepRun.cost_usd).label("cost_usd"),
        _ticket_estimated().label("cost_estimated"),
        Ticket.admitted_at,
        Ticket.closed_at,
        Ticket.quarantined_at,
        Ticket.updated_at,
        _current_attempt().label("attempt"),
    )
    # An inner join: `process_version_id` is NOT NULL with a foreign key, so a ticket without its
    # snapshot is a constraint violation rather than a row this table has to render around.
    return stmt.join(ProcessVersion, ProcessVersion.id == Ticket.process_version_id)


def _ticket_row(r: Any) -> TicketRow:
    return TicketRow(
        id=int(r[0]),
        project_id=int(r[1]),
        external_key=r[2],
        title=r[3],
        current_step=r[4],
        status=r[5],
        latest_run_status=r[6],
        park_reason=r[7],
        owner_at_admission=r[8],
        process_version_id=int(r[9]),
        process_key=r[10],
        attempts=int(r[11]),
        input_tokens=int(r[12]),
        output_tokens=int(r[13]),
        cost_usd=Decimal(r[14]),
        cost_estimated=bool(r[15]),
        admitted_at=r[16],
        closed_at=r[17],
        quarantined_at=r[18],
        updated_at=r[19],
        attempt=None if r[20] is None else int(r[20]),
    )


async def project_tickets(
    session: AsyncSession,
    project_id: int,
    *,
    status: str | None = None,
    open_only: bool = False,
) -> list[TicketRow]:
    """Every ticket in a project, newest first — the dashboard's ticket table.

    Ordered by `id` descending, not `admitted_at`: identity is the total order, and two tickets
    admitted in the same pass share a `now()`. Not paginated — a project's ticket count is bounded
    by its repo's issues.
    """
    stmt = _ticket_rows_stmt().where(Ticket.project_id == project_id)
    if status is not None:
        # Hits ticket_project_status_idx (project_id, status).
        stmt = stmt.where(Ticket.status == status)
    if open_only:
        # `closed_at IS NULL`, matching pipeline_board — see its docstring.
        stmt = stmt.where(Ticket.closed_at.is_(None))
    rows = (await session.execute(stmt.order_by(Ticket.id.desc()))).all()
    return [_ticket_row(r) for r in rows]


TicketState = Literal["running", "blocked", "completed", "exited", "open", "all"]

BlockedOn = Literal[
    "quarantined", "gate", "escalated", "interrupted", "waiting", "ceiling", "rollover"
]

#: What releases each kind of blocked ticket: an MCP tool name, or for a gate the human step no
#: tool may take (design.md §7.3), where `{pull}` and `{host}` are the project's own. A rollover
#: resumes itself on the same tick.
NEXT_ACTION: dict[BlockedOn, str | None] = {
    "quarantined": "factorial_ticket_requeue",
    "gate": "Review the {pull} on {host}.",
    "escalated": "factorial_ticket_unblock",
    "interrupted": "factorial_ticket_resume",
    "waiting": "factorial_ticket_resume",
    "ceiling": "A person presses Resume in the dashboard.",
    "rollover": None,
}

_PARKED_ON: dict[str, BlockedOn] = {
    ParkReason.USER: "interrupted",
    ParkReason.EXITED: "interrupted",
    ParkReason.IDLE: "waiting",
    ParkReason.CEILING: "ceiling",
    ParkReason.ROLLOVER: "rollover",
}


def blocked_clause() -> ColumnElement[bool]:
    """The one definition of a blocked ticket: open, and either waiting on a person or parked.

    `waiting_gate` counts, because a gate is a human's move. Quarantine counts whatever the status
    says, because the loop has stopped leasing the ticket (decision 31). `select_tickets` and the
    projects list's counts both read this, so a list and its count cannot disagree.
    """
    return and_(
        Ticket.closed_at.is_(None),
        or_(
            Ticket.status.in_((TicketStatus.BLOCKED, TicketStatus.WAITING_GATE)),
            Ticket.quarantined_at.is_not(None),
        ),
    )


def _state_clause(state: TicketState, closed_since: datetime) -> ColumnElement[bool]:
    match state:
        case "running":
            return and_(Ticket.status == TicketStatus.RUNNING, Ticket.quarantined_at.is_(None))
        case "blocked":
            return blocked_clause()
        case "completed":
            return and_(Ticket.status == TicketStatus.DONE, Ticket.closed_at >= closed_since)
        case "exited":
            return and_(Ticket.status == TicketStatus.EXITED, Ticket.closed_at >= closed_since)
        case "open":
            return Ticket.closed_at.is_(None)
        case "all":
            return or_(Ticket.closed_at.is_(None), Ticket.closed_at >= closed_since)


def _in_organization(organization_id: int) -> ColumnElement[bool]:
    """The ticket belongs to one of the organization's projects."""
    return Ticket.project_id.in_(
        select(Project.id).where(Project.organization_id == organization_id)
    )


async def select_tickets(
    session: AsyncSession,
    *,
    organization_id: int,
    project_ids: Sequence[int] | None,
    state: TicketState,
    closed_since: datetime,
    limit: int,
) -> tuple[list[TicketRow], int]:
    """Tickets in one state, newest first, across `project_ids` (every project of the organization
    when None), plus how many matched before `limit` — so a caller can say the list was cut.

    `closed_since` bounds the states that include closed tickets (`completed`, `exited`, `all`);
    the open ones ignore it.
    """
    where = and_(_state_clause(state, closed_since), _in_organization(organization_id))
    if project_ids is not None:
        where = and_(where, Ticket.project_id.in_(project_ids))
    total = (
        await session.execute(select(func.count()).select_from(Ticket).where(where))
    ).scalar_one()
    stmt = _ticket_rows_stmt().where(where).order_by(Ticket.id.desc()).limit(limit)
    rows = (await session.execute(stmt)).all()
    return [_ticket_row(r) for r in rows], int(total)


def blocked_on(row: TicketRow) -> BlockedOn | None:
    """What a ticket `blocked_clause` admits is waiting for; None for any other ticket.

    Quarantine comes first: until a requeue, the loop acts on no other release.
    """
    if row.closed_at is not None:
        return None
    if row.quarantined_at is not None:
        return "quarantined"
    if row.status == TicketStatus.WAITING_GATE:
        return "gate"
    if row.status != TicketStatus.BLOCKED:
        return None
    if row.latest_run_status != StepRunStatus.INTERRUPTED:
        return "escalated"
    # A run left interrupted with no park event to name a reason still wants a resume:
    # `request_unblock` refuses any interrupted run.
    return _PARKED_ON.get(row.park_reason or "", "interrupted")


async def cost_per_ticket(
    session: AsyncSession, project_id: int, *, since: datetime | None = None
) -> list[TicketCost]:
    """Cost per issue for one project. With `since`, over the runs that ended since then, as
    `delivery_metrics` counts its window's spend; a ticket with none is left out.

    Grouped by ticket id as well as `external_key` so two sources that reuse a key cannot merge.
    """
    cost = func.coalesce(func.sum(StepRun.cost_usd), 0).label("cost")
    tokens = func.coalesce(func.sum(_run_tokens()), 0).label("tokens")
    stmt: Select[Any] = (
        select(Ticket.id, Ticket.external_key, cost, tokens)
        .join(StepRun, StepRun.ticket_id == Ticket.id)
        .where(Ticket.project_id == project_id)
        .group_by(Ticket.id, Ticket.external_key)
        .order_by(Ticket.id)
    )
    if since is not None:
        stmt = stmt.where(StepRun.ended_at >= since)
    rows = (await session.execute(stmt)).all()
    return [
        TicketCost(
            ticket_id=int(r[0]),
            external_key=r[1],
            cost_usd=Decimal(r[2]),
            tokens=int(r[3]),
        )
        for r in rows
    ]


#: A run on one of these is billed to a subscription: its `cost_usd` is an API-rate equivalent
#: (`CostSource`), which the dashboard says beside the figure.
_SUBSCRIPTION_TYPES: Final = (RuntimeType.CLAUDE_SUBSCRIPTION, RuntimeType.CODEX_SUBSCRIPTION)


@dataclass(frozen=True, slots=True)
class ProjectSpend:
    """What a whole project has used, summed over every attempt of every ticket.

    Tokens stay split into input and output rather than added together the way `TicketCost` adds
    them: the two halves are priced differently, and a single total hides which of them a project
    is heavy in.
    """

    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    #: See `TicketRow.cost_estimated`.
    cost_estimated: bool
    #: The cache-read part of `input_tokens`, where a substrate reported one.
    cached_input_tokens: int
    #: Every `step_run` row, gates included; `priced_runs` have a `cost_usd`, and
    #: `estimated_runs` are the priced ones at list price.
    runs: int
    priced_runs: int
    estimated_runs: int
    #: Runs on a registry runtime of a subscription type (`_SUBSCRIPTION_TYPES`).
    subscription_runs: int


async def project_spend(session: AsyncSession, project_id: int) -> ProjectSpend:
    """The project's lifetime spend, in one row.

    Summed from `step_run` rather than added up from the ticket rows the table already draws,
    because that table is filtered by the status chips: a summary computed from it would move
    whenever the reader changed the filter, and describe the selection instead of the project.
    """
    stmt: Select[Any] = (
        select(
            func.coalesce(func.sum(StepRun.input_tokens), 0),
            func.coalesce(func.sum(StepRun.output_tokens), 0),
            func.coalesce(func.sum(StepRun.cost_usd), 0),
            func.coalesce(func.bool_or(StepRun.cost_source == CostSource.ESTIMATED), False),
            func.coalesce(func.sum(StepRun.cached_input_tokens), 0),
            func.count(StepRun.id),
            func.count(StepRun.cost_usd),
            func.count(StepRun.id).filter(StepRun.cost_source == CostSource.ESTIMATED),
            func.count(StepRun.id).filter(Runtime.type.in_(_SUBSCRIPTION_TYPES)),
        )
        .select_from(StepRun)
        .join(Ticket, Ticket.id == StepRun.ticket_id)
        .outerjoin(Runtime, Runtime.id == StepRun.runtime_id)
        .where(Ticket.project_id == project_id)
    )
    row = (await session.execute(stmt)).one()
    return ProjectSpend(
        input_tokens=int(row[0]),
        output_tokens=int(row[1]),
        cost_usd=Decimal(row[2]),
        cost_estimated=bool(row[3]),
        cached_input_tokens=int(row[4]),
        runs=int(row[5]),
        priced_runs=int(row[6]),
        estimated_runs=int(row[7]),
        subscription_runs=int(row[8]),
    )


@dataclass(frozen=True, slots=True)
class RunHistoryRow:
    """One step run with its ticket, for a list across tickets (`step_run_history`)."""

    step_run_id: int
    ticket_id: int
    external_key: str
    step_name: str
    kind: str
    attempt: int
    status: str
    model: str | None
    started_at: datetime | None
    ended_at: datetime | None
    #: None until the run has both ends.
    duration_seconds: float | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    cost_source: str | None
    #: Who forced a SUCCEEDED run past its failed conditions, or an APPROVED gate past its
    #: review (decision 78), else None.
    forced_by: str | None
    #: When a redo set the run aside (decision 76): history, not where the ticket stands.
    superseded_at: datetime | None = None


async def step_run_history(
    session: AsyncSession,
    *,
    organization_id: int,
    project_id: int | None,
    ticket_id: int | None,
    status: str | None,
    since: datetime | None,
    limit: int,
    after_id: int | None,
) -> list[RunHistoryRow]:
    """Newest first, by id: `after_id` is the last id of the previous page, so a run created
    while a client pages never repeats or shifts a page. `since` bounds `started_at`. A forced
    run is not `succeeded`, nor a forced gate `approved`."""
    duration = func.extract("epoch", StepRun.ended_at - StepRun.started_at)
    stmt: Select[Any] = (
        select(
            StepRun.id,
            StepRun.ticket_id,
            Ticket.external_key,
            StepRun.step_name,
            StepRun.kind,
            StepRun.attempt,
            StepRun.status,
            StepRun.model,
            StepRun.started_at,
            StepRun.ended_at,
            duration,
            StepRun.input_tokens,
            StepRun.output_tokens,
            StepRun.cost_usd,
            StepRun.cost_source,
            StepRun.forced_by,
            StepRun.superseded_at,
        )
        .join(Ticket, Ticket.id == StepRun.ticket_id)
        .order_by(StepRun.id.desc())
        .limit(limit)
    )
    stmt = stmt.where(_in_organization(organization_id))
    if project_id is not None:
        stmt = stmt.where(Ticket.project_id == project_id)
    if ticket_id is not None:
        stmt = stmt.where(StepRun.ticket_id == ticket_id)
    if status is not None:
        stmt = stmt.where(StepRun.status == status)
    if status in (StepRunStatus.SUCCEEDED, StepRunStatus.APPROVED):
        stmt = stmt.where(StepRun.forced_by.is_(None))
    if since is not None:
        stmt = stmt.where(StepRun.started_at >= since)
    if after_id is not None:
        stmt = stmt.where(StepRun.id < after_id)
    rows = (await session.execute(stmt)).all()
    return [
        RunHistoryRow(
            step_run_id=int(r[0]),
            ticket_id=int(r[1]),
            external_key=r[2],
            step_name=r[3],
            kind=r[4],
            attempt=int(r[5]),
            status=r[6],
            model=r[7],
            started_at=r[8],
            ended_at=r[9],
            duration_seconds=None if r[10] is None else float(r[10]),
            input_tokens=r[11],
            output_tokens=r[12],
            cost_usd=r[13],
            cost_source=r[14],
            forced_by=r[15],
            superseded_at=r[16],
        )
        for r in rows
    ]


async def in_flight_runs(session: AsyncSession, project_id: int) -> list[InFlightRun]:
    """Agent runs still executing and gates still waiting — the "in-flight agents" panel."""
    stmt = (
        select(
            StepRun.id,
            StepRun.ticket_id,
            Ticket.external_key,
            StepRun.step_name,
            StepRun.kind,
            StepRun.attempt,
            StepRun.status,
            StepRun.runtime_run_id,
            StepRun.started_at,
            StepRun.created_at,
        )
        .join(Ticket, Ticket.id == StepRun.ticket_id)
        .where(Ticket.project_id == project_id, StepRun.status.in_(IN_FLIGHT_STATUSES))
        .order_by(StepRun.created_at, StepRun.id)
    )
    rows = (await session.execute(stmt)).all()
    return [
        InFlightRun(
            step_run_id=int(r[0]),
            ticket_id=int(r[1]),
            external_key=r[2],
            step_name=r[3],
            kind=r[4],
            attempt=int(r[5]),
            status=r[6],
            runtime_run_id=r[7],
            started_at=r[8],
            created_at=r[9],
        )
        for r in rows
    ]


async def recent_events(
    session: AsyncSession,
    project_id: int,
    limit: int = 100,
    after_id: int | None = None,
    ticket_id: int | None = None,
) -> list[EventRow]:
    """The audit feed, keyset-paginated on `id` and returned oldest-first.

    Pagination is on `id`, never `created_at`: a timestamp is not unique, so a poller resuming
    from one silently drops events written in the same tick.

    `ticket_id` narrows the feed to one ticket's events (hits `event_ticket_idx (ticket_id, id)`).
    """
    stmt = select(
        Event.id,
        Event.type,
        Event.ticket_id,
        Event.step_run_id,
        Event.details,
        Event.created_at,
    ).where(Event.project_id == project_id)
    if after_id is not None:
        stmt = stmt.where(Event.id > after_id)
    if ticket_id is not None:
        stmt = stmt.where(Event.ticket_id == ticket_id)
    stmt = stmt.order_by(Event.id).limit(limit)

    rows = (await session.execute(stmt)).all()
    return [
        EventRow(
            id=int(r[0]),
            type=r[1],
            ticket_id=r[2],
            step_run_id=r[3],
            details=_details(r[4]),
            created_at=r[5],
        )
        for r in rows
    ]


def _run_tokens() -> Any:
    """Input plus output; NULL on a gate, an action or a check reads as zero. Added as NUMERIC: a
    report the worker clamped holds BIGINT's maximum in both columns, whose BIGINT sum overflows."""
    return cast(func.coalesce(StepRun.input_tokens, 0), Numeric) + func.coalesce(
        StepRun.output_tokens, 0
    )
