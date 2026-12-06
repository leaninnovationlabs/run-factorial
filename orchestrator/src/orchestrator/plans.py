"""What core asks of an organization's plan: whether its work may start, how many managed runs
and hours it gets, and how much of its Claude credit is left.

Billing, usage and the plan's limits are a separate package, `orchestrator.billing`. Where it is
absent every organization is unmetered: no hold, no weekly hours, no credit limit, and only the
managed key's own concurrency limit (`ManagedSandbox.limit_for`) applies.
"""

from __future__ import annotations

import importlib
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import Organization
from orchestrator.settings import ManagedModel, ManagedSandbox

if TYPE_CHECKING:
    from fastapi import APIRouter

    from orchestrator.db.session import SessionScope
    from orchestrator.settings import Settings
    from orchestrator.worker.sandbox_limit import LimitReached

__all__ = ["Compute", "Credit", "Plans", "Unmetered", "load_plans"]


@dataclass(frozen=True, slots=True)
class Compute:
    """One organization's weekly managed hours and how much of them is used."""

    limit_hours: int
    used_seconds: int
    resets_at: datetime

    @property
    def exhausted(self) -> bool:
        return self.used_seconds >= self.limit_hours * 3600


@dataclass(frozen=True, slots=True)
class Credit:
    """One organization's monthly Claude credit on the deployment's key."""

    limit_usd: int
    used_usd: Decimal
    resets_at: datetime

    @property
    def exhausted(self) -> bool:
        return self.used_usd >= self.limit_usd


class Plans(Protocol):
    def metered(self, managed: ManagedSandbox) -> bool:
        """Whether any organization can have weekly hours, so a wake must count them."""
        ...

    def starts(self, organization: Organization, managed: ManagedSandbox, *, now: datetime) -> int:
        """The concurrent managed runs allowed."""
        ...

    def hours(
        self, organization: Organization, managed: ManagedSandbox, *, now: datetime
    ) -> int | None:
        """The weekly managed hours; None is unlimited."""
        ...

    async def without_access(
        self, session: AsyncSession, organization_id: int, *, now: datetime
    ) -> bool:
        """The organization may start nothing, on any key."""
        ...

    async def compute(
        self, session: AsyncSession, organization_id: int, limit_hours: int, *, now: datetime
    ) -> Compute: ...

    async def credit_exhausted(
        self, session: AsyncSession, organization_id: int, model: ManagedModel, *, now: datetime
    ) -> Credit | None:
        """The month's credit on the deployment's Claude key, when it is used up."""
        ...

    def trial_ends_at(self, *, first: bool, now: datetime) -> datetime | None:
        """A new organization's trial; `first` is its creator's first organization."""
        ...

    def organization_fields(self, organization: Organization, *, now: datetime) -> dict[str, Any]:
        """The plan's fields of `OrganizationOut`."""
        ...

    def hold_comment(self, step_name: str, reached: LimitReached) -> str | None:
        """The issue comment a new hold of the plan writes."""
        ...

    def org_routers(self) -> Sequence[APIRouter]: ...

    def webhook_routers(self) -> Sequence[APIRouter]: ...

    def worker_tasks(
        self, settings: Settings, scope: SessionScope, stopping: Any
    ) -> Sequence[Coroutine[Any, Any, None]]: ...


class Unmetered:
    def metered(self, managed: ManagedSandbox) -> bool:
        return False

    def starts(self, organization: Organization, managed: ManagedSandbox, *, now: datetime) -> int:
        return managed.limit_for(organization.slug)

    def hours(
        self, organization: Organization, managed: ManagedSandbox, *, now: datetime
    ) -> int | None:
        return None

    async def without_access(
        self, session: AsyncSession, organization_id: int, *, now: datetime
    ) -> bool:
        return False

    async def compute(
        self, session: AsyncSession, organization_id: int, limit_hours: int, *, now: datetime
    ) -> Compute:
        return Compute(limit_hours=limit_hours, used_seconds=0, resets_at=now)

    async def credit_exhausted(
        self, session: AsyncSession, organization_id: int, model: ManagedModel, *, now: datetime
    ) -> Credit | None:
        return None

    def trial_ends_at(self, *, first: bool, now: datetime) -> datetime | None:
        return None

    def organization_fields(self, organization: Organization, *, now: datetime) -> dict[str, Any]:
        return {}

    def hold_comment(self, step_name: str, reached: LimitReached) -> str | None:
        return None

    def org_routers(self) -> Sequence[APIRouter]:
        return ()

    def webhook_routers(self) -> Sequence[APIRouter]:
        return ()

    def worker_tasks(
        self, settings: Settings, scope: SessionScope, stopping: Any
    ) -> Sequence[Coroutine[Any, Any, None]]:
        return ()


def load_plans(settings: Settings | None = None) -> Plans:
    """The billing package's plans for `settings` (the defaults when None), or `Unmetered`."""
    try:
        billing = importlib.import_module("orchestrator.billing")
    except ModuleNotFoundError as exc:
        if exc.name != "orchestrator.billing":
            raise
        return Unmetered()
    return billing.plans_for(settings)
