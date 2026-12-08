"""The Projects page's sums: one row per project of an organization, read once."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import CostSource, Event, Organization, TicketStatus
from orchestrator.events.analytics import USAGE_WEEKS, period_figures, projects_usage
from orchestrator.events.read_models import project_spend
from orchestrator.events.types import EventType
from tests.api_harness import make_run, seed_project, seed_ticket

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


def _done(project_id: int, ticket_id: int, at: datetime) -> Event:
    return Event(
        project_id=project_id,
        ticket_id=ticket_id,
        type=EventType.TICKET_DONE,
        details={},
        created_at=at,
    )


async def test_a_projects_row_agrees_with_its_own_dashboard(async_session: AsyncSession) -> None:
    """A card states a project's velocity, done count and spend, and the dashboard one click
    away states them again. Two rules for one figure would show a reader two numbers."""
    now = datetime.now(UTC)
    project = await seed_project(async_session)
    first = await seed_ticket(async_session, project, status=TicketStatus.DONE)
    first.admitted_at = now - timedelta(days=21)
    second = await seed_ticket(async_session, project, status=TicketStatus.DONE)
    second.admitted_at = now - timedelta(days=14)
    still_open = await seed_ticket(async_session, project)
    still_open.admitted_at = now - timedelta(days=2)
    latest = now - timedelta(hours=3)
    async_session.add_all(
        [
            make_run(first.id, "build", 1, cost="1.25", started_at=now - timedelta(days=20)),
            make_run(
                second.id,
                "build",
                1,
                cost="2.50",
                source=CostSource.ESTIMATED,
                started_at=now - timedelta(days=13),
            ),
            make_run(still_open.id, "build", 1, cost="0.75", started_at=latest),
            _done(project.id, first.id, now - timedelta(days=19)),
            _done(project.id, second.id, now - timedelta(days=12)),
        ]
    )
    await async_session.flush()

    (row,) = [
        each
        for each in await projects_usage(async_session, project.organization_id, as_of=now)
        if each.project_id == project.id
    ]
    dashboard = await period_figures(
        async_session, project.id, since=now - timedelta(days=21), until=now
    )
    lifetime = await project_spend(async_session, project.id)

    assert row.done == dashboard.tickets_done == 2
    assert row.velocity_per_week == pytest.approx(dashboard.velocity_per_week)
    assert row.velocity_per_week == pytest.approx(2 / 3)
    assert (row.cost_usd, row.cost_estimated) == (lifetime.cost_usd, lifetime.cost_estimated)
    assert (row.cost_usd, row.cost_estimated) == (Decimal("4.50"), True)
    assert row.last_run_at == latest + timedelta(minutes=10)


async def test_a_project_with_no_tickets_has_nothing_to_report(
    async_session: AsyncSession,
) -> None:
    """A project made last week is on the page too. It has no velocity, which is not a
    velocity of zero, and its weeks are still drawn."""
    now = datetime.now(UTC)
    project = await seed_project(async_session)

    (row,) = [
        each
        for each in await projects_usage(async_session, project.organization_id, as_of=now)
        if each.project_id == project.id
    ]

    assert (row.done, row.velocity_per_week, row.last_run_at) == (0, None, None)
    assert (row.cost_usd, row.cost_estimated) == (Decimal(0), False)
    assert [week.done for week in row.done_by_week] == [0] * USAGE_WEEKS


async def test_the_weeks_are_whole_utc_weeks_ending_with_this_one(
    async_session: AsyncSession,
) -> None:
    """The bars are read left to right as time, so a gap or a week out of place would draw a
    project's history wrong. A ticket done twice in a week is one ticket done."""
    as_of = datetime(2026, 9, 16, 15, 0, tzinfo=UTC)  # a Wednesday
    project = await seed_project(async_session)
    once = await seed_ticket(async_session, project, status=TicketStatus.DONE)
    twice = await seed_ticket(async_session, project, status=TicketStatus.DONE)
    long_ago = await seed_ticket(async_session, project, status=TicketStatus.DONE)
    for ticket in (once, twice, long_ago):
        ticket.admitted_at = datetime(2026, 5, 4, 9, 0, tzinfo=UTC)
    async_session.add_all(
        [
            _done(project.id, once.id, datetime(2026, 9, 14, 0, 5, tzinfo=UTC)),
            _done(project.id, twice.id, datetime(2026, 9, 8, 10, 0, tzinfo=UTC)),
            _done(project.id, twice.id, datetime(2026, 9, 10, 10, 0, tzinfo=UTC)),
            # Before the eight weeks: counted as done, drawn in no bar.
            _done(project.id, long_ago.id, datetime(2026, 6, 1, 10, 0, tzinfo=UTC)),
        ]
    )
    await async_session.flush()

    (row,) = [
        each
        for each in await projects_usage(async_session, project.organization_id, as_of=as_of)
        if each.project_id == project.id
    ]

    assert [week.week_start for week in row.done_by_week] == [
        date(2026, 7, 27) + timedelta(weeks=n) for n in range(USAGE_WEEKS)
    ]
    assert [week.done for week in row.done_by_week] == [0, 0, 0, 0, 0, 0, 1, 1]
    assert row.done == 3


async def test_another_organizations_projects_are_not_in_the_answer(
    async_session: AsyncSession,
) -> None:
    """The route is the organization's. A row from another tenant here would show its spend to
    people who are not in it."""
    now = datetime.now(UTC)
    other = Organization(slug=f"org-{uuid4().hex[:12]}", name="Other", updated_by="test")
    async_session.add(other)
    await async_session.flush()
    mine = await seed_project(async_session)
    theirs = await seed_project(async_session, organization_id=other.id)
    ticket = await seed_ticket(async_session, theirs)
    async_session.add(make_run(ticket.id, "build", 1, cost="9.00"))
    await async_session.flush()

    ids = {
        row.project_id
        for row in await projects_usage(async_session, mine.organization_id, as_of=now)
    }

    assert mine.id in ids
    assert theirs.id not in ids


async def test_the_route_serves_one_row_for_each_project(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await seed_project(async_session)
    ticket = await seed_ticket(async_session, project)
    async_session.add(make_run(ticket.id, "build", 1, cost="1.50"))
    await async_session.flush()

    response = await client.get("/api/orgs/default/projects/usage", headers=auth)

    assert response.status_code == 200
    body = response.json()
    assert datetime.fromisoformat(body["as_of"]).tzinfo is not None
    (row,) = [each for each in body["projects"] if each["project_id"] == project.id]
    assert Decimal(row["cost_usd"]) == Decimal("1.50")
    assert row["cost_estimated"] is False
    assert row["done"] == 0
    assert row["velocity_per_week"] is None
    assert len(row["done_by_week"]) == USAGE_WEEKS
    assert set(row["done_by_week"][0]) == {"week_start", "done"}
    assert row["last_run_at"] is not None
