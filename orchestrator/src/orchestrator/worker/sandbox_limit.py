"""The Factorial Managed Key's limits: how many active runs on it an organization, and the whole
pool, may have at one time, and how many hours of it an organization may use in a week
(the plan's, `orchestrator.plans`). A start past any waits on its step; nothing fails and no
attempt is spent.

The weekly hours hold new starts and stop nothing that runs, so an organization can go past
them. A hold for hours can last days, so it is the one that also writes an issue comment. They
also refuse what wakes an ended run's sandbox: a person's resume, a preview's start, a session
view (`run_compute_exhausted`). A session's own rollover is never asked.

Only RUNNING runs count toward the concurrency limits. A session waiting at its prompt for a
person (IDLE) holds no place, because lanes wait on people often and two such tickets would hold
every other ticket of an organization. For those limits only new attempts are asked: a resume,
a preview and an inspection wake a sandbox that already exists. So a resumed session can take an
organization over its limit for a while, and the sandboxes alive in E2B, active and idle together,
can exceed it; E2B's project limit and spending limit are the hard stops.

The concurrency limit is exact inside one worker process, which is all decision 40 runs per
database. A pass reconciles its tickets at once, each in a transaction that commits only after its
spawn returns, so the committed count alone would let every ticket of a burst start: each start
that passed is reserved in `SandboxStarts` until its transaction ends, and the next check counts
it. No database lock is taken, and nothing is held across a spawn. A second worker, in decision
40's accepted gap, counts only what the first committed and can overshoot; E2B's own project limit
is the hard stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import (
    Event,
    Organization,
    Project,
    Runtime,
    StepRun,
    StepRunStatus,
    Ticket,
    current_runs,
)
from orchestrator.events import EventType
from orchestrator.factorial.runtimes import model_key_of, sandbox_key_of
from orchestrator.plans import Compute, Credit, Plans
from orchestrator.settings import ManagedModel, ManagedSandbox

if TYPE_CHECKING:
    from orchestrator.worker.tick_context import _Tick

#: IDLE is left out on purpose: a session waiting for a person must not hold a start back.
_ACTIVE: Final = (StepRunStatus.RUNNING,)


@dataclass(frozen=True, slots=True)
class LimitReached:
    scope: Literal["billing", "organization", "pool", "compute", "credit"]
    #: Runs, hours for `compute`, or USD for `credit`.
    limit: int
    running: int
    #: `compute` and `credit` only.
    resets_at: datetime | None = None
    used_seconds: int | None = None
    used_usd: Decimal | None = None

    def details(self) -> dict[str, Any]:
        """What an event says of it."""
        said: dict[str, Any] = {
            "scope": self.scope,
            "limit": self.limit,
            "running": self.running,
        }
        if self.resets_at is not None:
            said["resets_at"] = self.resets_at.isoformat()
            if self.used_usd is not None:
                said["used_usd"] = str(self.used_usd)
            else:
                said["used_seconds"] = self.used_seconds
        return said


@dataclass(slots=True)
class SandboxStarts:
    """The managed starts that passed the limit in this process and whose ticket's transaction
    has not ended: `ticket.id -> organization.id`. Released by `worker.loop._reconcile_leased`."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    in_flight: dict[int, int] = field(default_factory=dict)

    async def reserve(
        self,
        session: AsyncSession,
        ticket_id: int,
        organization: Organization,
        managed: ManagedSandbox,
        *,
        now: datetime,
        plans: Plans,
    ) -> LimitReached | None:
        """`sandbox_limit` with the other tickets' starts in flight counted. A start under every
        limit is reserved; one held drops any reservation of its own."""
        async with self.lock:
            others = {t: o for t, o in self.in_flight.items() if t != ticket_id}
            reached = await sandbox_limit(
                session, organization, managed, now=now, in_flight=others, plans=plans
            )
            if reached is None:
                self.in_flight[ticket_id] = organization.id
            else:
                self.in_flight.pop(ticket_id, None)
            return reached

    def release(self, ticket_id: int) -> None:
        self.in_flight.pop(ticket_id, None)


#: An organization the plan gives no access starts nothing, on any key.
BILLING_HOLD: Final = LimitReached("billing", 0, 0)


async def run_without_access(
    session: AsyncSession, run: StepRun, plans: Plans, *, now: datetime
) -> bool:
    """`Plans.without_access` for the organization of `run`'s ticket."""
    organization_id = await session.scalar(
        select(Project.organization_id)
        .join(Ticket, Ticket.project_id == Project.id)
        .where(Ticket.id == run.ticket_id)
    )
    assert organization_id is not None
    return await plans.without_access(session, organization_id, now=now)


#: What a person is told when work waits on billing.
NO_PLAN_WORDS: Final = "this organization has no active trial or subscription"


async def managed_running(session: AsyncSession, organization_id: int | None = None) -> int:
    """Active runs on managed runtimes, of `organization_id` or of every organization."""
    query = (
        select(func.count(StepRun.id))
        .join(Ticket, Ticket.id == StepRun.ticket_id)
        .join(Runtime, Runtime.id == StepRun.runtime_id)
        .where(
            current_runs(Ticket.generation),
            StepRun.status.in_(_ACTIVE),
            Runtime.details["sandbox_key"].astext == "managed",
        )
    )
    if organization_id is not None:
        query = query.where(Runtime.organization_id == organization_id)
    return await session.scalar(query) or 0


async def sandbox_limit(
    session: AsyncSession,
    organization: Organization,
    managed: ManagedSandbox,
    *,
    now: datetime,
    in_flight: Mapping[int, int] | None = None,
    plans: Plans,
) -> LimitReached | None:
    """The limit a new managed sandbox of `organization` would pass, or None. `in_flight` is
    starts not committed yet (`SandboxStarts`). The organization's limits come before the pool's:
    they are the ones a person can act on. A key with no runs or no hours for the organization
    comes first of all, as `organization` with a limit of 0: no reset releases it."""
    pending = in_flight or {}
    limit = plans.starts(organization, managed, now=now)
    running = await managed_running(session, organization.id) + sum(
        1 for owner in pending.values() if owner == organization.id
    )
    hours = plans.hours(organization, managed, now=now)
    if limit > 0 and hours is not None:
        compute = await plans.compute(session, organization.id, hours, now=now)
        if compute.exhausted:
            return LimitReached(
                "compute",
                hours,
                running,
                resets_at=compute.resets_at,
                used_seconds=compute.used_seconds,
            )
    if running >= limit:
        return LimitReached("organization", limit, running)
    pool = await managed_running(session) + len(pending)
    if pool >= managed.pool_limit:
        return LimitReached("pool", managed.pool_limit, pool)
    return None


async def _compute_exhausted(
    session: AsyncSession,
    runtime: Runtime | None,
    organization: Organization,
    managed: ManagedSandbox,
    *,
    now: datetime,
    plans: Plans,
) -> Compute | None:
    """The organization's allowance when `runtime` is on the managed key and it is used up, or
    is 0; else None. The runtime's current key decides, so a move to an own key frees it."""
    if runtime is None or sandbox_key_of(runtime.details) != "managed":
        return None
    hours = plans.hours(organization, managed, now=now)
    if hours is None:
        return None
    compute = await plans.compute(session, organization.id, hours, now=now)
    return compute if compute.exhausted else None


async def run_compute_exhausted(
    session: AsyncSession,
    run: StepRun,
    managed: ManagedSandbox,
    *,
    now: datetime,
    plans: Plans,
) -> Compute | None:
    """`_compute_exhausted` for the sandbox `run` ended in. Reads nothing where no allowance is
    configured."""
    if not plans.metered(managed) or run.runtime_id is None:
        return None
    runtime = await session.get(Runtime, run.runtime_id)
    if runtime is None or sandbox_key_of(runtime.details) != "managed":
        return None
    organization = (
        await session.scalars(
            select(Organization)
            .join(Project, Project.organization_id == Organization.id)
            .join(Ticket, Ticket.project_id == Project.id)
            .where(Ticket.id == run.ticket_id)
        )
    ).one()
    return await _compute_exhausted(
        session, runtime, organization, managed, now=now, plans=plans
    )


async def credit_exhausted(
    session: AsyncSession,
    runtime: Runtime | None,
    organization_id: int,
    model: ManagedModel,
    *,
    now: datetime,
    plans: Plans,
) -> Credit | None:
    """The organization's Claude credit when `runtime` is on the deployment's Claude key and
    the month's credit is used, or the key is missing (limit 0); else None. The runtime's
    current key decides, so a move to an own key frees it."""
    if runtime is None or model_key_of(runtime.details) != "managed":
        return None
    if model.anthropic_api_key is None:
        return Credit(limit_usd=0, used_usd=Decimal(0), resets_at=datetime.max)
    return await plans.credit_exhausted(session, organization_id, model, now=now)


def credit_hold(credit: Credit) -> LimitReached:
    if credit.limit_usd == 0:
        return LimitReached("credit", 0, 0)
    return LimitReached(
        "credit", credit.limit_usd, 0, resets_at=credit.resets_at, used_usd=credit.used_usd
    )


def credit_words(credit: Credit) -> str:
    if credit.limit_usd == 0:
        return "the Factorial Managed Key is not available on this deployment"
    return f"this organization used its ${credit.limit_usd:.2f} model credit for the month"


def month_reset_words(resets_at: datetime) -> str:
    return f"{resets_at:%Y-%m-%d} 00:00 UTC"


def compute_details(compute: Compute) -> dict[str, str]:
    """What an event says of a refusal for hours: nothing where no reset releases it."""
    return {} if compute.limit_hours == 0 else {"resets_at": compute.resets_at.isoformat()}


def compute_words(compute: Compute) -> str:
    """Why the managed key will not wake a sandbox, as a clause."""
    if compute.limit_hours == 0:
        return "the Factorial Managed Key is not available to this organization"
    hours = hours_words(compute.limit_hours)
    return f"this organization used its {hours} of compute time for the week"


def hours_words(hours: int) -> str:
    return f"{hours} hour{'' if hours == 1 else 's'}"


def reset_words(resets_at: datetime) -> str:
    return f"Monday, {resets_at:%Y-%m-%d} 00:00 UTC"


async def note_sandbox_limit_waiting(
    tick: _Tick, step_name: str, reached: LimitReached, *, attempt: int, runtime: str
) -> None:
    """Say once per entry of `step_name` that its start waits on `reached`, and again only when
    the scope, the limit, the reset or the held attempt changes: a count that moves is not news.
    A held retry names its own attempt so the ticket's newest event never names an attempt that
    has run. The first hold for hours of an entry and a reset also comments on the issue."""
    details = reached.details()
    resets_at = details.get("resets_at")
    entered_id = (
        await tick.session.scalar(
            select(Event.id)
            .where(
                Event.ticket_id == tick.ticket.id,
                Event.type == EventType.STEP_ENTERED,
                Event.details["step"].astext == step_name,
            )
            .order_by(Event.id.desc())
            .limit(1)
        )
        or 0
    )
    said = (entered_id, step_name, reached.scope, reached.limit, attempt, resets_at)
    if tick.deps.sandbox_limit_seen.get(tick.ticket.id) == said:
        return
    # After a worker restart empties the memo, the log keeps it once per entry. The memo is set
    # only from the log, so a tick that rolls back its event leaves nothing remembered.
    waits = select(Event.details).where(
        Event.ticket_id == tick.ticket.id,
        Event.type == EventType.SANDBOX_LIMIT_WAITING,
        Event.details["step"].astext == step_name,
        Event.id > entered_id,
    )
    last = await tick.session.scalar(waits.order_by(Event.id.desc()).limit(1))
    if last is not None and (
        last.get("scope"),
        last.get("limit"),
        last.get("attempt"),
        last.get("resets_at"),
    ) == (reached.scope, reached.limit, attempt, resets_at):
        tick.deps.sandbox_limit_seen[tick.ticket.id] = said
        return
    first = (
        not await tick.session.scalar(
            select(waits.where(Event.details["scope"].astext == "billing").exists())
        )
        if reached.scope == "billing"
        # Asked of the whole entry, not of `last`: a retry or a changed allowance is said again
        # in the timeline, and is no second comment.
        else reached.resets_at is not None
        and not await tick.session.scalar(
            select(
                waits.where(
                    Event.details["resets_at"].astext == resets_at,
                    # The week's hours and the month's credit can reset at the same moment.
                    Event.details["scope"].astext == reached.scope,
                ).exists()
            )
        )
    )
    if first and (comment := tick.deps.plans.hold_comment(step_name, reached)) is not None:
        tick.plan.comments.append(comment)
    await tick.emit(
        EventType.SANDBOX_LIMIT_WAITING,
        step=step_name,
        attempt=attempt,
        runtime=runtime,
        **details,
    )

