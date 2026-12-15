"""What a run was given (`GET /step-runs/{id}/inputs`), read against the ticket's PINNED process:
names and locations, never content, built as `worker.inputs._resolve_inputs` builds them. A file
links at the commit the run started on, under the run's own slug; without the slug the template
is listed as its glob, unlinked."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.registry import project_forge, project_people
from orchestrator.api.schemas.tickets import InputOut
from orchestrator.api.services.outputs import pinned_config
from orchestrator.config import AgentStep, GateStep, ProcessConfig
from orchestrator.config.models.process import FileInput, InputRef
from orchestrator.db.models import EnteredBy, Event, Project, StepRun, StepRunStatus, Ticket
from orchestrator.events import EventType
from orchestrator.events.outputs import outputs_observation, spawn_heads
from orchestrator.forge.host import github_host
from orchestrator.worker.branches import exact, run_slug
from orchestrator.worker.gate_conflicts import was_conflict_send_back
from orchestrator.worker.inputs import dashboard_feedback
from orchestrator.worker.templates import glob_template, ticket_values

__all__ = ["blob_url", "run_inputs"]

_SOURCE_NAMES: Final = {
    "ticket_body": "Ticket body",
    "ticket_comments": "Ticket comments",
    "pr_review_comments": "Review comments",
}

async def run_inputs(
    session: AsyncSession, ticket: Ticket, run: StepRun, project: Project
) -> list[InputOut]:
    config = await pinned_config(session, ticket)
    step = config.find_step(run.step_name)
    items: list[InputOut] = []
    if isinstance(step, AgentStep):
        values = ticket_values(
            ticket, repo=project.github_repo, people=await project_people(session, project)
        )
        slug = await run_slug(session, values, step, run)
        commit = await _read_at(session, run, step, values, slug)
        gitlab = await project_forge(session, project) == "gitlab"

        def listed(inputs: Sequence[InputRef]) -> None:
            for item in inputs:
                if isinstance(item, FileInput):
                    path = exact(item.file, values, slug)
                    url = None
                    if path is not None and commit:
                        url = blob_url(
                            project.github_repo, commit, path, gitlab=gitlab, project=project
                        )
                    name = path or glob_template(item.file, values)
                    items.append(InputOut(name=name, kind="file", path=name, url=url))
                else:
                    items.append(InputOut(name=_SOURCE_NAMES[item.source], kind=item.source))

        listed(step.inputs)
        on_reject, change_request = await _rework(session, ticket, config, step, run)
        listed(on_reject)
        if change_request:
            items.append(InputOut(name="Change request", kind="change_request"))
        if await _retry_briefed(session, ticket, run):
            items.append(InputOut(name="Retry briefing", kind="retry_briefing"))
        if await _redo_note(session, ticket, step, run):
            items.append(InputOut(name="Redo note", kind="redo_note"))
    answers = await session.execute(
        select(Event.details, Event.created_at)
        .where(
            Event.ticket_id == ticket.id,
            Event.step_run_id == run.id,
            Event.type == EventType.SESSION_RESUME_REQUESTED,
        )
        .order_by(Event.id)
    )
    for details, at in answers:
        answer = details.get("answer")
        if isinstance(answer, str) and answer:
            items.append(InputOut(name="Your answer", kind="answer", text=answer, at=at))
    return items


async def _read_at(
    session: AsyncSession,
    run: StepRun,
    step: AgentStep,
    values: Mapping[str, str],
    slug: str | None,
) -> str | None:
    """The commit the run's checkout started on, where its spawn recorded its own branch; else
    the run's output commit, since a branch cut fresh from the base records no head."""
    heads = await spawn_heads(session, run)
    branch = exact(step.workspace.branch, values, slug)
    if branch is not None and branch in heads:
        return heads[branch]
    observed = await outputs_observation(session, run)
    commit = observed.get("commit") if observed else None
    return commit if isinstance(commit, str) and commit else None


async def _before_run(session: AsyncSession, run: StepRun) -> int | None:
    """The run's first event id: what was decided before it started is older than this."""
    return await session.scalar(select(func.min(Event.id)).where(Event.step_run_id == run.id))


async def _rework(
    session: AsyncSession, ticket: Ticket, config: ProcessConfig, step: AgentStep, run: StepRun
) -> tuple[Sequence[InputRef], bool]:
    """`worker.inputs._rework_inputs` read back for `run`: the first gate in config order whose
    run before it stood rejected for `step`, its `onReject.inputs`, and whether a dashboard
    change request was honoured."""
    if run.attempt <= 1:
        return (), False
    for gate in config.steps:
        if not isinstance(gate, GateStep):
            continue
        on_reject = gate.gate.on_reject
        if on_reject is None or on_reject.rerun_step != step.name:
            continue
        gate_run = await session.scalar(
            select(StepRun)
            .where(
                StepRun.ticket_id == ticket.id,
                StepRun.step_name == gate.name,
                StepRun.generation == run.generation,
                StepRun.id < run.id,
            )
            .order_by(StepRun.id.desc())
            .limit(1)
        )
        if (
            gate_run is None
            or StepRunStatus(gate_run.status) != StepRunStatus.REJECTED
            or await was_conflict_send_back(session, gate_run)
        ):
            continue
        feedback = await dashboard_feedback(session, ticket.id, gate_run.id)
        if on_reject.inputs or feedback is not None:
            return on_reject.inputs, feedback is not None
    return (), False


async def _retry_briefed(session: AsyncSession, ticket: Ticket, run: StepRun) -> bool:
    """A person's Retry started this attempt, so it was told why the last one failed
    (`worker.retries`); a failure retry the loop starts carries no briefing."""
    if run.entered_by != EnteredBy.RETRY:
        return False
    asked = await session.scalars(
        select(Event.id).where(
            Event.ticket_id == ticket.id,
            Event.type == EventType.STEP_RETRY_REQUESTED,
            Event.details["step"].as_string() == run.step_name,
            Event.details["next_attempt"].as_integer() == run.attempt,
        )
    )
    for request_id in asked:
        refused = await session.scalar(
            select(Event.id).where(
                Event.ticket_id == ticket.id,
                Event.type == EventType.STEP_RETRY_REFUSED,
                Event.details["request_id"].as_integer() == request_id,
            )
        )
        if refused is None:
            return True
    return False


async def _redo_note(
    session: AsyncSession, ticket: Ticket, step: AgentStep, run: StepRun
) -> bool:
    """`worker.inputs._redo_inputs` read back for `run`: the note of the redo that entered it,
    when one was typed."""
    if run.entered_by != EnteredBy.REDO:
        return False
    query = (
        select(Event.details)
        .where(Event.ticket_id == ticket.id, Event.type == EventType.STEP_REDONE)
        .order_by(Event.id.desc())
        .limit(1)
    )
    if (first := await _before_run(session, run)) is not None:
        query = query.where(Event.id < first)
    redone = await session.scalar(query)
    if (
        redone is None
        or redone.get("target_step") != step.name
        or redone.get("generation") != run.generation
    ):
        return False
    asked = await session.scalar(
        select(Event.details).where(
            Event.id == redone.get("request_id"),
            Event.ticket_id == ticket.id,
            Event.type == EventType.REDO_REQUESTED,
        )
    )
    note = None if asked is None else asked.get("note")
    return isinstance(note, str) and bool(note.strip())


def blob_url(
    repo: str,
    commit: str,
    path: str,
    *,
    gitlab: bool = False,
    project: Project | None = None,
) -> str:
    if gitlab:
        from orchestrator.gitlab.urls import gitlab_blob_url

        return gitlab_blob_url(
            project.settings if project is not None else {},
            repo,
            commit,
            path,
        )
    origin = github_host(project.settings if project is not None else None).web_origin
    return f"{origin}/{repo}/blob/{commit}/{quote(path)}"
