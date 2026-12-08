"""The factory board's read model (`GET /api/orgs/{org}/overview`, tech-stack decision 27): one
row per ticket across an organization's projects, and why a ticket waits for a sandbox.

The rules in `read_models`' docstring hold here: nothing writes, and a query that needs a new
index needs a migration first.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, Select, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from orchestrator.db.models import (
    Event,
    ProcessVersion,
    Project,
    Runtime,
    StepRun,
    Ticket,
    TicketStatus,
    current_runs,
)
from orchestrator.events.read_models import (
    _current_attempt,
    _latest_run_status,
    _park_reason,
    _run_tokens,
    _ticket_estimated,
    _ticket_runs,
    _ticket_sum,
)
from orchestrator.events.types import EventType

__all__ = [
    "OverviewTicket",
    "factory_overview",
    "sandbox_waits",
]


@dataclass(frozen=True, slots=True)
class SandboxWait:
    """Why a ticket waits for a sandbox right now (`EventType.SANDBOX_LIMIT_WAITING`)."""

    scope: str
    limit: int
    running: int
    runtime: str
    #: The organization's runtime of that slug, or None once it is gone.
    runtime_id: int | None
    #: When the weekly hours reset, for `compute`.
    resets_at: datetime | None


async def sandbox_waits(
    session: AsyncSession,
    *,
    ticket_id: int | None = None,
    organization_id: int | None = None,
    now: datetime | None = None,
) -> dict[int, SandboxWait]:
    """The tickets waiting for a sandbox now, by ticket id: one query for one ticket or for a
    whole organization's board.

    The newest `sandbox_limit_waiting` alone does not say so: the start may have happened since.
    It holds while the ticket is still open on that event's step, the step was not entered again
    after it, and the attempt it names has no run of the current generation (a run row is the
    start). A wait for hours ends at its reset, before the worker asks again.
    """
    now = now or datetime.now(UTC)
    held = aliased(Event)
    newer = aliased(Event)
    entered = aliased(Event)
    attempt = cast(held.details["attempt"].astext, Integer)
    stmt = (
        select(Ticket.id, held.details, Runtime.id)
        .select_from(held)
        .join(Ticket, Ticket.id == held.ticket_id)
        .join(Project, Project.id == Ticket.project_id)
        .outerjoin(
            Runtime,
            and_(
                Runtime.organization_id == Project.organization_id,
                Runtime.slug == held.details["runtime"].astext,
            ),
        )
        .where(
            held.type == EventType.SANDBOX_LIMIT_WAITING,
            Ticket.status.in_((TicketStatus.RUNNING, TicketStatus.WAITING_GATE)),
            held.details["step"].astext == Ticket.current_step,
            ~exists().where(
                newer.ticket_id == held.ticket_id,
                newer.type == EventType.SANDBOX_LIMIT_WAITING,
                newer.id > held.id,
            ),
            ~exists().where(
                entered.ticket_id == held.ticket_id,
                entered.type == EventType.STEP_ENTERED,
                entered.details["step"].astext == Ticket.current_step,
                entered.id > held.id,
            ),
            ~exists().where(
                StepRun.ticket_id == Ticket.id,
                StepRun.step_name == Ticket.current_step,
                StepRun.attempt == attempt,
                current_runs(Ticket.generation),
            ),
        )
    )
    if ticket_id is not None:
        stmt = stmt.where(Ticket.id == ticket_id)
    if organization_id is not None:
        stmt = stmt.where(Project.organization_id == organization_id)
    waits = {
        int(ticket): SandboxWait(
            scope=str(details["scope"]),
            limit=int(details["limit"]),
            running=int(details["running"]),
            runtime=str(details["runtime"]),
            runtime_id=runtime_id,
            resets_at=_moment(details.get("resets_at")),
        )
        for ticket, details, runtime_id in await session.execute(stmt)
    }
    return {
        ticket: wait
        for ticket, wait in waits.items()
        if wait.resets_at is None or wait.resets_at > now
    }


def _moment(value: object) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else None


@dataclass(frozen=True, slots=True)
class OverviewTicket:
    """One ticket as the factory board draws it: its lane, and the three figures it shades by."""

    ticket_id: int
    project_id: int
    external_key: str
    #: Observed issue title, or None for a ticket that has not ticked since revision 0005.
    title: str | None
    current_step: str
    status: str
    #: Which ADLC lane this ticket runs, from the snapshot it pinned. The board badges it and
    #: deliberately does not band by it — with several processes per project, step names are no
    #: longer stable even within one project, which is why `factory-board/model.ts` bands on
    #: `TicketStatus` instead.
    process_key: str
    #: Status of the highest attempt at `current_step`, or None — see `_latest_run_status`. It is
    #: what puts an interrupted ticket in the Gate lane rather than beside the escalations.
    latest_run_status: str | None
    #: See `TicketRow.park_reason`.
    park_reason: str | None
    #: `step_run` rows across every step — "has this ticket run at all", not a retry count.
    runs: int
    #: Attempt number at the step it is on now, counted from the ticket's last restart, or None
    #: before its first run there. `attempt > 1` is Retrying.
    attempt: int | None
    cost_usd: Decimal
    #: See `TicketRow.cost_estimated`.
    cost_estimated: bool
    tokens: int
    minutes: float
    #: See `TicketRow.quarantined_at`.
    quarantined_at: datetime | None
    #: See `sandbox_waits`.
    sandbox_wait: SandboxWait | None = None


async def factory_overview(
    session: AsyncSession, done_days: int, organization_id: int
) -> list[OverviewTicket]:
    """Every ticket on one organization's factory board, across its projects.

    One query rather than three per project: the board is a read model like the cost report beside
    it, and a client-side join of costs onto tickets would be the same work done worse.

    Closed tickets stay for `done_days`, because Done is the biggest lane on a healthy board and an
    empty one would misreport the factory — but all of history would swamp it.

    Correlated subqueries rather than a join and GROUP BY, for the same reason `project_tickets`
    uses one: an admitted ticket has no `step_run` rows, and a join would drop it out of its own
    lane.
    """
    cutoff = datetime.now(UTC) - timedelta(days=done_days)
    attempt = _current_attempt().label("attempt")
    seconds = (
        select(
            func.coalesce(func.sum(func.extract("epoch", StepRun.ended_at - StepRun.started_at)), 0)
        )
        .where(
            StepRun.ticket_id == Ticket.id,
            StepRun.started_at.is_not(None),
            StepRun.ended_at.is_not(None),
        )
        .scalar_subquery()
        .label("seconds")
    )
    stmt: Select[Any] = (
        select(
            Ticket.id,
            Ticket.project_id,
            Ticket.external_key,
            Ticket.title,
            Ticket.current_step,
            Ticket.status,
            ProcessVersion.process_key,
            _latest_run_status(),
            _park_reason(),
            _ticket_runs().label("runs"),
            attempt,
            _ticket_sum(StepRun.cost_usd).label("cost"),
            _ticket_estimated().label("cost_estimated"),
            _ticket_sum(_run_tokens()).label("tokens"),
            seconds,
            Ticket.quarantined_at,
        )
        .join(ProcessVersion, ProcessVersion.id == Ticket.process_version_id)
        .join(Project, Project.id == Ticket.project_id)
        .where(
            Project.organization_id == organization_id,
            or_(Ticket.closed_at.is_(None), Ticket.closed_at >= cutoff),
        )
        .order_by(Ticket.project_id, Ticket.id)
    )
    rows = (await session.execute(stmt)).all()
    waits = await sandbox_waits(session, organization_id=organization_id)
    return [
        OverviewTicket(
            ticket_id=int(r[0]),
            project_id=int(r[1]),
            external_key=r[2],
            title=r[3],
            current_step=r[4],
            status=r[5],
            process_key=r[6],
            latest_run_status=r[7],
            park_reason=r[8],
            runs=int(r[9]),
            attempt=None if r[10] is None else int(r[10]),
            cost_usd=Decimal(r[11]),
            cost_estimated=bool(r[12]),
            tokens=int(r[13]),
            minutes=round(float(r[14]) / 60, 2),
            quarantined_at=r[15],
            sandbox_wait=waits.get(int(r[0])),
        )
        for r in rows
    ]
