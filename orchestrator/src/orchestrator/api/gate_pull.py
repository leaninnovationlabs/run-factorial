"""Live pull-request lookup for a ticket waiting on a human gate.

The timeline records whichever MR the gate opened on; the worker re-resolves the pick every
tick (`worker/templates.find_pr`). This read gives the dashboard the same live answer for
links and banners without waiting for a new `gate_waiting` event.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import ProjectBindings
from orchestrator.config import GateStep, ProcessConfig
from orchestrator.db.models import ProcessVersion, Ticket, TicketStatus
from orchestrator.github.state import PullRequestState
from orchestrator.worker.templates import find_pr, glob_template, resolve_slug, ticket_values

__all__ = ["observed_gate_pull_request"]


async def observed_gate_pull_request(
    session: AsyncSession, ticket: Ticket, bindings: ProjectBindings
) -> PullRequestState | None:
    key = ticket.external_key
    if ticket.status != TicketStatus.WAITING_GATE or bindings.tracker.keys.parse(key) != key:
        return None
    content = (
        await session.execute(
            select(ProcessVersion.content).where(ProcessVersion.id == ticket.process_version_id)
        )
    ).scalar_one()
    config = ProcessConfig.model_validate(content)
    step = config.step(ticket.current_step)
    if not isinstance(step, GateStep):
        return None

    values = ticket_values(ticket, repo=bindings.code_repo, people=bindings.people)
    slug = await resolve_slug(session, ticket, config, values)
    if slug is not None:
        values["slug"] = slug

    head = glob_template(step.gate.pr.head, values)
    base = glob_template(step.gate.pr.base, values)
    return find_pr(await bindings.snapshot(key).pull_requests(), head, base)
