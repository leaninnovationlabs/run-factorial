from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from orchestrator.api.schemas.common import _Out

__all__ = [
    "OverviewProjectOut",
    "OverviewResponse",
    "OverviewTicketOut",
    "SandboxWaitOut",
]


# ----------------------------------------------------------------------------- overview


class SandboxWaitOut(_Out):
    """Why a ticket waits for a sandbox now: the Factorial Managed Key's limit
    (`events.sandbox_waits`). `scope` is `organization`, `pool` or `compute` (its weekly hours are
    used: `limit` is hours, and `resets_at` says when they return), `credit` (the month's Claude
    credit is used: `limit` is dollars) or `billing` (no active trial or subscription, on any
    key); a `limit` of 0 means the key is not available to the
    organization."""

    scope: str
    limit: int
    running: int
    #: The waiting runtime's slug, and its id while it exists, for a link to its page.
    runtime: str
    runtime_id: int | None = None
    resets_at: datetime | None = None


class OverviewProjectOut(_Out):
    id: int
    name: str
    active: bool


class OverviewTicketOut(_Out):
    ticket_id: int
    project_id: int
    external_key: str
    title: str | None = None
    current_step: str
    status: str
    #: See `TicketListItem.process_key`. The board badges it per row and deliberately does not
    #: band by it — step names are no longer stable within a project, so the bands stay on status.
    process_key: str
    #: See `TicketListItem.latest_run_status`. Here it is what puts an interrupted ticket in the
    #: board's Gate lane instead of beside the escalations in Error.
    latest_run_status: str | None = None
    #: See `TicketListItem.park_reason`.
    park_reason: str | None = None
    runs: int
    attempt: int | None
    cost_usd: Decimal
    #: See `ProjectSpendOut.cost_estimated`.
    cost_estimated: bool
    tokens: int
    minutes: float
    #: See `TicketDetail.quarantined_at`.
    quarantined_at: datetime | None = None
    #: See `TicketDetail.sandbox_wait`.
    sandbox_wait: SandboxWaitOut | None = None


class OverviewResponse(_Out):
    """Every project and every ticket the factory board draws, in one answer."""

    projects: list[OverviewProjectOut]
    tickets: list[OverviewTicketOut]
    done_days: int
