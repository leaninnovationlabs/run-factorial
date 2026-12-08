from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from orchestrator.api.schemas.common import Money, ProjectSpendOut, Span, _Out
from orchestrator.db.models import EnteredBy
from orchestrator.events.analytics import Outcome

__all__ = [
    "ClosedTicketOut",
    "DashboardLifetimeOut",
    "DashboardLimitsOut",
    "ExtremesOut",
    "LargestRunOut",
    "LeadTimeOut",
    "LongestGateOut",
    "MostAttemptsOut",
    "OpenGateOut",
    "OutcomeCountsOut",
    "OutcomeSpendOut",
    "PerDoneOut",
    "PeriodFiguresOut",
    "PeriodTicketsOut",
    "ProjectDashboardOut",
    "ProjectUsageOut",
    "ProjectsUsageOut",
    "RunCountsOut",
    "SlowestDoneOut",
    "SpendBucketOut",
    "SpendFoldOut",
    "StepSegmentOut",
    "StepTimeOut",
    "TicketSpendOut",
    "TicketStepCostsOut",
    "TimeSplitOut",
    "UnmergedSpendOut",
    "WeekOut",
    "WindowSpendOut",
]


# ---------------------------------------------------------------------------- dashboard
#
# `GET /projects/{id}/dashboard` (tech-stack decision 61). Money is `Decimal`, serialized as a
# string like every other cost field; durations are seconds; every sum carries `cost_estimated`
# (data-model.md, `step_run.cost_source`).


class StepTimeOut(_Out):
    """One `(process_key, step, kind)` row of the steps-and-gates table
    (`events.analytics.StepTime`): active run time for an agent, check or action, paused time
    left out; for a gate the wait from opening to decision."""

    process_key: str
    step: str
    kind: str
    runs: int
    median_seconds: float
    #: None under `limits.p90_min_runs` runs, where a 90th percentile is one outlier.
    p90_seconds: float | None = None
    max_seconds: float


class OutcomeCountsOut(_Out):
    """Tickets by what they became. `open` is the complement of the two stored outcomes."""

    done: int
    exited: int
    open: int
    total: int


class PerDoneOut(_Out):
    """Lifetime cost per ticket done (`events.analytics.DoneCost`)."""

    tickets: int
    #: None when nothing is done yet; `—` on the tile, never `$0`.
    mean_usd: Money | None = None
    median_usd: Money | None = None
    #: See `ProjectSpendOut.cost_estimated`; covers both figures.
    cost_estimated: bool


class RunCountsOut(_Out):
    """How runs were priced: the project's lifetime (`events.read_models.ProjectSpend`) or one
    period's (`events.analytics.RunCounts`)."""

    total: int
    #: Runs with a `cost_usd` at all, and how many of those are list-price estimates.
    priced: int
    estimated: int
    #: Runs on a registry runtime of a `*_subscription` type: their dollar figures are API-rate
    #: equivalents, not an invoice (`docs/data-model.md`, cost_source).
    subscription: int
    #: The cache-read part of the matching `spend.input_tokens`.
    cached_input_tokens: int


class DashboardLifetimeOut(_Out):
    """The project's whole history, whatever `span` says. The page's cards read `period`; this
    stays for MCP callers, and the Spend card's all-time line reads it."""

    #: The same read the board carries (`project_spend`), served here too so the tiles and the
    #: sections under them come from one request with one clock.
    spend: ProjectSpendOut
    tickets: OutcomeCountsOut
    per_done: PerDoneOut
    runs: RunCountsOut


class WindowSpendOut(_Out):
    """Usage over a period's runs (`events.analytics.WindowSpend`)."""

    input_tokens: int
    output_tokens: int
    cost_usd: Money
    cost_estimated: bool


class PeriodTicketsOut(_Out):
    """Distinct tickets with that closure in the period, and the tickets admitted in it."""

    done: int
    exited: int
    admitted: int


class LeadTimeOut(_Out):
    """Admission to done over the tickets done in the period, each to its latest done there."""

    tickets: int
    #: None when nothing was done.
    median_seconds: float | None = None


class PeriodFiguresOut(_Out):
    """The cards' figures over one period (`events.analytics.PeriodFigures`). A run counts in
    the period it ended in, or started in while it runs; a closure in the period of its event."""

    spend: WindowSpendOut
    runs: RunCountsOut
    tickets: PeriodTicketsOut
    #: The tickets done in the period, each priced over its whole life.
    per_done: PerDoneOut
    #: Done tickets per 7 days of the period; None for a period under a day.
    velocity_per_week: float | None = None
    lead_time: LeadTimeOut
    #: Runs in the period a person forced past their failed conditions (decision 78).
    forced_steps: int = 0


class TimeSplitOut(_Out):
    """Where the lead time of the tickets done in the window went, each over its whole life
    (`events.analytics.TimeSplit`): agent, check and action runs less their paused time; gate
    waits, cut-short ones included; runs parked for a person; and the rest as idle, floored at
    zero per ticket."""

    tickets: int
    lead_seconds: float
    agent_seconds: float
    gate_seconds: float
    paused_seconds: float
    idle_seconds: float


class OpenGateOut(_Out):
    """A gate waiting for a decision now, whatever the span (`events.analytics.OpenGate`)."""

    ticket_id: int
    external_key: str
    title: str | None = None
    step: str
    attempt: int
    waiting_since: datetime


class OutcomeSpendOut(_Out):
    """Spend by what the ticket became (`events.analytics.OutcomeSpend`)."""

    outcome: Outcome
    #: Under a span, the tickets of the outcome with a run in it; under `all`, every ticket of
    #: it, unrun ones included. The outcome is the ticket's status now.
    tickets: int
    cost_usd: Money
    tokens: int
    cost_estimated: bool


class TicketSpendOut(_Out):
    """One bar of cost by ticket (`events.analytics.TicketSpend`)."""

    ticket_id: int
    external_key: str
    #: See `TicketListItem.title`.
    title: str | None = None
    status: str
    #: `step_run` rows in the span across every step, gates included; under `all` it is the
    #: count `TicketListItem` shows.
    attempts: int
    tokens: int
    cost_usd: Money
    cost_estimated: bool


class SpendFoldOut(_Out):
    """The tickets a top-N list did not draw, in one row (`events.analytics.SpendFold`)."""

    tickets: int
    cost_usd: Money
    cost_estimated: bool


class StepSegmentOut(_Out):
    """One attempt of one step of one ticket, as a segment of its bar
    (`events.analytics.StepCost`)."""

    step: str
    kind: str
    attempt: int
    #: `StepRunOut.entered_by`: `reject_rerun` and `redo` are rework, `retry` a retry; null is a
    #: row from before revision 0023 that no `step_entered` names, and it is neither.
    entered_by: EnteredBy | None = None
    status: str
    #: See `StepRunOut.model` and `StepRunOut.runtime_kind`. NULL on gates and actions.
    model: str | None = None
    runtime_kind: str | None = None
    #: The registry runtime's `type` when the run named one (`RuntimeType`), else NULL.
    runtime_type: str | None = None
    #: Active seconds, `ended_at - started_at` less `parked_seconds`; None while the run is live
    #: or was never started.
    seconds: float | None = None
    #: Where the time view draws the attempt, and the gaps between attempts.
    started_at: datetime | None = None
    ended_at: datetime | None = None
    parked_seconds: float
    tokens: int
    #: Zero, not null, for a gate; the page draws only the agent attempts and lists gates nowhere.
    cost_usd: Money
    cost_estimated: bool
    #: `StepRunOut.forced_by`.
    forced_by: str | None = None
    #: `StepRunOut.superseded_at`.
    superseded_at: datetime | None = None


class TicketStepCostsOut(_Out):
    """Where one ticket's steps spent, segments in run order."""

    ticket_id: int
    external_key: str
    title: str | None = None
    #: Every kind of attempt in the span, while the page draws only agent attempts; the two agree
    #: while checks and actions report no cost.
    cost_usd: Money
    cost_estimated: bool
    segments: list[StepSegmentOut]


class SpendBucketOut(_Out):
    """One rule-defined bucket of spend that produced no merged change
    (`events.analytics.SpendBucket`). `count` is attempts for `rework`, `failed` and
    `set_aside`, tickets for `exited`."""

    count: int
    cost_usd: Money
    cost_estimated: bool


class UnmergedSpendOut(_Out):
    """`events.analytics.UnmergedSpend`: the four rules, and their union."""

    #: Attempts entered by `reject_rerun` or `redo`.
    rework: SpendBucketOut
    #: Every run of a ticket whose status is `exited`.
    exited: SpendBucketOut
    #: Attempts that ended `failed` or `timeout`.
    failed: SpendBucketOut
    #: Agent attempts a redo set aside: work thrown away, never merged.
    set_aside: SpendBucketOut
    #: The four buckets as one set of runs, so a failed attempt on an exited ticket counts once.
    total_usd: Money
    cost_estimated: bool


class ClosedTicketOut(_Out):
    """A ticket that closed in a week (`events.analytics.ClosedTicket`)."""

    ticket_id: int
    external_key: str
    outcome: Literal["done", "exited"]


class WeekOut(_Out):
    """One UTC week starting Monday (`events.analytics.WeekSummary`), zero-filled."""

    week_start: date
    done: int
    exited: int
    #: Spend of the runs the span rule places in the week: `ended_at`, else `started_at`, else
    #: `created_at`.
    cost_usd: Money
    cost_estimated: bool
    #: The tickets done or exited in the week, `done` first, then `exited`, each by key.
    closed: list[ClosedTicketOut]


class LargestRunOut(_Out):
    """The costliest agent run (`events.analytics.LargestRun`)."""

    ticket_id: int
    external_key: str
    title: str | None = None
    step: str
    attempt: int
    model: str | None = None
    cost_usd: Money
    cost_estimated: bool
    tokens: int
    seconds: float | None = None


class MostAttemptsOut(_Out):
    """The `(ticket, step)` with the most attempts (`events.analytics.MostAttempts`)."""

    ticket_id: int
    external_key: str
    title: str | None = None
    step: str
    attempts: int
    #: How many of those were rework after a gate rejection or a redo, how many retries after a
    #: failure, and what the rework cost.
    rework: int
    retries: int
    cost_usd: Money
    rework_cost_usd: Money
    cost_estimated: bool


class LongestGateOut(_Out):
    """The gate that waited longest, to a decision or to the exit that cut it short
    (`events.analytics.LongestGate`)."""

    ticket_id: int
    external_key: str
    title: str | None = None
    step: str
    attempt: int
    status: str
    seconds: float


class SlowestDoneOut(_Out):
    """The ticket done in the span with the longest lead time, and its longest single gate wait
    (`events.analytics.SlowestDone`)."""

    ticket_id: int
    external_key: str
    title: str | None = None
    lead_seconds: float
    #: None when the ticket passed no gate.
    wait_step: str | None = None
    wait_seconds: float | None = None


class ExtremesOut(_Out):
    """The callouts (`events.analytics.RunExtremes`). Each is None when its rule finds nothing,
    and the page draws nothing."""

    largest_run: LargestRunOut | None = None
    most_attempts: MostAttemptsOut | None = None
    longest_gate: LongestGateOut | None = None
    slowest_done: SlowestDoneOut | None = None
    #: The first of `open_gates`: a NOW figure, whatever the span.
    longest_open_wait: OpenGateOut | None = None


class DashboardLimitsOut(_Out):
    """The constants the service cut the lists at, so the page can say "top 12 of 17"."""

    by_ticket: int
    step_costs: int
    open_gates: int
    #: Runs a step or gate needs before its p90 is served.
    p90_min_runs: int


# `GET /orgs/{org}/projects/usage`: the Projects page's sums, one row per project
# (`events.analytics.projects_usage`). Money and durations follow the dashboard's rules above.


class WeekDoneOut(_Out):
    #: A UTC Monday.
    week_start: date
    done: int


class ProjectUsageOut(_Out):
    project_id: int
    #: Distinct tickets done, over the project's whole life.
    done: int
    #: Done tickets a week since the first admission; null under a day and before any ticket.
    velocity_per_week: float | None = None
    #: The last eight weeks, oldest first, the current week last.
    done_by_week: list[WeekDoneOut]
    cost_usd: Money
    #: See `ProjectSpendOut.cost_estimated`.
    cost_estimated: bool
    #: When a run last started or ended; null before the first.
    last_run_at: datetime | None = None


class ProjectsUsageOut(_Out):
    #: The one clock read every figure is as of.
    as_of: datetime
    projects: list[ProjectUsageOut]


class ProjectDashboardOut(_Out):
    """Every figure the project dashboard draws, in one answer (tech-stack decision 61).

    `period` and every section cover the window, `since` up to `as_of`. Three fields do not:
    `lifetime` is the whole history, and `open_now` and `open_gates` are now. Bounded by
    `limits`, never by the number of runs.
    """

    project_id: int
    span: Span
    #: Monday 00:00 UTC whole weeks back from `as_of`'s week, clipped to the first admission;
    #: the first admission for `all`; `as_of` for a project with no tickets.
    since: datetime
    #: One clock read at the top of the request: the window's end and the figures' freshness.
    as_of: datetime
    #: True when the span reached back before the first ticket, so `since` is its admission.
    clipped: bool
    #: Start of the period of the same length before `since`; None unless the project lived
    #: through all of it, so never for `all` or a clipped window.
    previous_since: datetime | None = None
    lifetime: DashboardLifetimeOut
    period: PeriodFiguresOut
    #: `period` over `[previous_since, since)`, for the change line.
    previous: PeriodFiguresOut | None = None
    #: Tickets neither done nor exited, now.
    open_now: int
    time_split: TimeSplitOut
    #: Gates waiting now, longest first, cut at `limits.open_gates`.
    open_gates: list[OpenGateOut]
    #: Always three rows, in the order done, open, exited, zero-filled.
    by_outcome: list[OutcomeSpendOut]
    #: Tickets that ran in the span, by cost descending, cut at `limits.by_ticket`.
    by_ticket: list[TicketSpendOut]
    #: The rest of the tickets that ran, or None when `by_ticket` holds them all.
    by_ticket_rest: SpendFoldOut | None = None
    #: Admitted tickets that never ran, over the whole lifetime whatever `span` says: nothing
    #: spent, which is a figure. A ticket that ran only before `since` is in neither this nor
    #: `by_ticket`, so under a span the two need not add up to `lifetime.tickets.total`.
    unrun_tickets: int
    #: The first `limits.step_costs` of `by_ticket`, each with its attempts.
    step_costs: list[TicketStepCostsOut]
    #: Ordered by first start in the project.
    steps: list[StepTimeOut]
    gates: list[StepTimeOut]
    unmerged: UnmergedSpendOut
    weeks: list[WeekOut]
    extremes: ExtremesOut
    limits: DashboardLimitsOut
