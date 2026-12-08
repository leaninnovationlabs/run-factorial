from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    WithJsonSchema,
)

__all__ = [
    "BoardCellOut",
    "BoardResponse",
    "CostReport",
    "EventFeed",
    "EventOut",
    "HealthResponse",
    "InFlightRunOut",
    "ProjectSpendOut",
    "Span",
    "TicketCostOut",
]


class _Out(BaseModel):
    """Response models are built from ORM rows and read-model dataclasses alike."""

    model_config = ConfigDict(from_attributes=True)


#: A sum of money, served as a decimal string. The plain string schema replaces the pattern
#: Pydantic gives `Decimal`, which an MCP client's schema-to-model parse warns it cannot enforce.
Money = Annotated[Decimal, WithJsonSchema({"type": "string"})]
#: `GET /projects/{id}/dashboard?span=`: the last four or twelve weeks, or the project's lifetime.
Span = Literal["4w", "12w", "all"]


# ------------------------------------------------------------------------------- health


class HealthResponse(_Out):
    status: str


class VersionOut(_Out):
    #: The commit the image was built from; null for a build with none, such as a local one.
    revision: str | None


# -------------------------------------------------------------------------------- board


class BoardCellOut(_Out):
    current_step: str
    status: str
    count: int


class InFlightRunOut(_Out):
    step_run_id: int
    ticket_id: int
    external_key: str
    step_name: str
    kind: str
    attempt: int
    status: str
    runtime_run_id: str | None = None
    started_at: datetime | None = None
    created_at: datetime


class ProjectSpendOut(_Out):
    """A project's usage across every attempt (`events.read_models.ProjectSpend`)."""

    input_tokens: int
    output_tokens: int
    cost_usd: Money
    #: True when any summed run's figure is a list-price estimate rather than a measured one
    #: (`StepRunOut.cost_source`): one estimated part makes the whole total an estimate.
    cost_estimated: bool


class BoardResponse(_Out):
    project_id: int
    cells: list[BoardCellOut]
    in_flight: list[InFlightRunOut]
    #: The project's own totals, carried by the board rather than by `ProjectDetail` because this
    #: is the project read the dashboard POLLS. The detail read is fetched once, so a figure
    #: parked on it would sit stale beside rows that keep moving.
    spend: ProjectSpendOut


# -------------------------------------------------------------------------------- events


class EventOut(_Out):
    id: int
    type: str
    ticket_id: int | None = None
    step_run_id: int | None = None
    details: dict[str, Any]
    created_at: datetime


class EventFeed(_Out):
    project_id: int
    #: Echoed back when the feed was filtered to one ticket (the external key the client sent).
    ticket: str | None = None
    events: list[EventOut]
    #: What the poller sends back as `after_id`. `None` means "nothing new yet, reuse your cursor".
    next_after_id: int | None = None


# --------------------------------------------------------------------------------- cost


class TicketCostOut(_Out):
    ticket_id: int
    external_key: str
    cost_usd: Decimal
    tokens: int


class CostReport(_Out):
    project_id: int
    tickets: list[TicketCostOut]
    total_cost_usd: Decimal
    total_tokens: int
