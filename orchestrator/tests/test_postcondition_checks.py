"""Each acceptance records every predicate call and whether it held, and a run serves its newest
record. A silent loss here shows the ticket page an attempt's expected results all unmarked, or
marks a call the verdict never asked as failed."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import StepRun
from orchestrator.events import EventType, append
from runtime.contract import RunStatus
from tests.api_harness import build_app, client_for, make_settings, seed_project, seed_ticket
from tests.reconcile_world import World, event_rows, run_tick

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def _details(world: World, kind: EventType) -> dict[str, Any]:
    (row,) = [r for r in await event_rows(world) if r.type == kind]
    return dict(row.details)


async def test_an_accepted_run_records_each_check_as_holding(world: World) -> None:
    await run_tick(world)
    world.github.deliver_spec(world.issue_number)
    world.adapter.complete(RunStatus.SUCCEEDED, summary="done")
    await run_tick(world)

    details = await _details(world, EventType.STEP_COMPLETED)
    assert details["checks"] == [
        {"call": 'branch_exists("spec/12-*")', "holds": True},
        {"call": 'pr_open("spec/12-*", "main")', "holds": True},
    ]


async def test_a_failed_acceptance_records_the_failing_check_and_leaves_the_rest_unasked(
    world: World,
) -> None:
    await run_tick(world)
    world.adapter.complete(RunStatus.SUCCEEDED, summary="done")
    await run_tick(world)

    details = await _details(world, EventType.POSTCONDITION_FAILED)
    assert details["checks"] == [
        {"call": 'branch_exists("spec/12-*")', "holds": False},
        {"call": 'pr_open("spec/12-*", "main")', "holds": None},
    ]


async def test_a_run_whose_events_predate_checks_serves_null(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    project = await seed_project(async_session)
    ticket = await seed_ticket(async_session, project)
    run = StepRun(
        ticket_id=ticket.id, step_name="plan", kind="agent", attempt=1, status="succeeded"
    )
    async_session.add(run)
    await async_session.flush()
    await append(
        async_session,
        type=EventType.STEP_COMPLETED,
        project_id=project.id,
        ticket_id=ticket.id,
        step_run_id=run.id,
        step="plan",
        attempt=1,
    )

    async with client_for(build_app(make_settings(), async_session)) as client:
        response = await client.get(f"/api/tickets/{ticket.id}", headers=auth)

    assert response.status_code == 200
    (entry,) = response.json()["step_runs"]
    assert entry["checks"] is None
