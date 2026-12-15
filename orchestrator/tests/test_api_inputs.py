"""A run's inputs: its declared sources and files by name and link, and the answers sent to it.
A wrong path links a person to a file the run never read; a lost answer hides what they told it."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.db.models import (
    Artifact,
    ArtifactDirection,
    ProcessVersion,
    StepRun,
    StepRunStatus,
    Ticket,
)
from orchestrator.events import EventType, append
from tests.api_harness import build_app, client_for, make_settings, seed_project, seed_ticket
from tests.reconcile_world import _process

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def _run(
    session: AsyncSession, *, branch: str | None, reject_inputs: list[str] | None = None
) -> StepRun:
    """A `plan` run whose step reads the ticket body and `specs/{ticket}-{slug}/spec.md`, that
    delivered `branch` (none when None) and whose outputs record a commit."""
    project = await seed_project(session)
    ticket = await seed_ticket(session, project, step="plan", external_key="1")
    raw = _process("proc").model_dump(mode="json", by_alias=True)
    raw["steps"][0]["inputs"] = ["ticket_body", {"file": "specs/{ticket}-{slug}/spec.md"}]
    if reject_inputs is not None:
        raw["steps"][1]["gate"]["onReject"]["inputs"] = reject_inputs
    version = await session.get_one(ProcessVersion, ticket.process_version_id)
    version.content = raw
    run = StepRun(
        ticket_id=ticket.id,
        step_name="plan",
        kind="agent",
        attempt=1,
        status=StepRunStatus.SUCCEEDED,
    )
    session.add(run)
    await session.flush()
    if branch is not None:
        session.add(
            Artifact(
                step_run_id=run.id,
                direction=ArtifactDirection.OUTPUT,
                kind="branch",
                locator={"branch": branch},
            )
        )
    await append(
        session,
        type=EventType.RUN_OUTPUTS_OBSERVED,
        project_id=project.id,
        ticket_id=ticket.id,
        step_run_id=run.id,
        commit="c" * 40,
        files=[],
    )
    await session.flush()
    return run


async def _items(session: AsyncSession, auth: dict[str, str], run: StepRun) -> list[Any]:
    async with client_for(build_app(make_settings(), session)) as client:
        response = await client.get(f"/api/step-runs/{run.id}/inputs", headers=auth)
    assert response.status_code == 200
    return response.json()["items"]


async def test_inputs_list_declared_sources_and_a_resolved_file_with_its_link(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    run = await _run(async_session, branch="spec/1-dense")

    items = await _items(async_session, auth, run)

    assert [(i["kind"], i["path"]) for i in items] == [
        ("ticket_body", None),
        ("file", "specs/1-dense/spec.md"),
    ]
    assert items[1]["url"].endswith("/specs/1-dense/spec.md")


async def test_a_sent_answer_is_listed_with_its_words(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    run = await _run(async_session, branch="spec/1-dense")
    ticket = await async_session.get_one(Ticket, run.ticket_id)
    await append(
        async_session,
        type=EventType.SESSION_RESUME_REQUESTED,
        project_id=ticket.project_id,
        ticket_id=ticket.id,
        step_run_id=run.id,
        step="plan",
        attempt=1,
        has_answer=True,
        answer="Use the compact rows",
    )

    items = await _items(async_session, auth, run)

    last = items[-1]
    assert {k: last[k] for k in ("name", "kind", "text")} == {
        "name": "Your answer",
        "kind": "answer",
        "text": "Use the compact rows",
    }
    assert last["at"] is not None


async def test_an_unresolved_glob_is_listed_without_a_link(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    run = await _run(async_session, branch=None)

    items = await _items(async_session, auth, run)

    assert items[1]["path"] == "specs/1-*/spec.md"
    assert items[1]["url"] is None


async def _attempt(session: AsyncSession, run: StepRun, *, branch: str, **fields: Any) -> StepRun:
    later = StepRun(
        ticket_id=run.ticket_id,
        step_name="plan",
        kind="agent",
        status=StepRunStatus.SUCCEEDED,
        **fields,
    )
    session.add(later)
    await session.flush()
    session.add(
        Artifact(
            step_run_id=later.id,
            direction=ArtifactDirection.OUTPUT,
            kind="branch",
            locator={"branch": branch},
        )
    )
    await session.flush()
    return later


async def test_a_file_input_uses_the_run_s_own_slug_once_a_later_attempt_chose_another(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    run = await _run(async_session, branch="spec/1-dense")
    await _attempt(async_session, run, branch="spec/1-other", attempt=2)

    items = await _items(async_session, auth, run)

    assert items[1]["path"] == "specs/1-dense/spec.md"


async def test_a_rework_lists_the_gate_s_reject_inputs_and_no_unasked_notes(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    run = await _run(async_session, branch="spec/1-dense", reject_inputs=["pr_review_comments"])
    gate = StepRun(
        ticket_id=run.ticket_id,
        step_name="spec_gate",
        kind="human_gate",
        attempt=1,
        status=StepRunStatus.REJECTED,
    )
    async_session.add(gate)
    await async_session.flush()
    rework = await _attempt(
        async_session, run, branch="spec/1-dense", attempt=2, entered_by="reject_rerun"
    )

    items = await _items(async_session, auth, rework)

    assert [i["kind"] for i in items] == ["ticket_body", "file", "pr_review_comments"]
