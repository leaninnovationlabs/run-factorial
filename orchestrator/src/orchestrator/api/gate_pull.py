"""Live pull-request lookup for a ticket waiting on a human gate.

The timeline records whichever MR the gate opened on; the worker re-resolves the pick every
tick (`worker/templates.find_pr`). This read gives the dashboard the same live answer for
links and banners without waiting for a new `gate_waiting` event.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import ProjectBindings
from orchestrator.adapters.state import StateSource
from orchestrator.config import GateStep, ProcessConfig
from orchestrator.db.models import ProcessVersion, Ticket, TicketStatus
from orchestrator.github.state import CheckRunState, PullRequestState
from orchestrator.worker.templates import find_pr, glob_template, resolve_slug, ticket_values

logger = logging.getLogger(__name__)

__all__ = ["CiState", "GateReviewState", "gate_review_state", "observed_gate_pull_request"]


CiState = Literal["passing", "failing", "pending", "none"]


@dataclass(frozen=True, slots=True)
class GateReviewState:
    """What the gate's card says of its pull request beyond the listing: CI on its head and the
    latest review verdicts. Read live for the card alone; nothing is stored. A read that fails
    leaves its own part empty and keeps the other."""

    #: None when the checks could not be read.
    ci: CiState | None
    #: Approvals of the head itself, as the gate counts them (`ReviewVerdict.approvals_at`).
    approved_by: tuple[str, ...]
    changes_requested_by: tuple[str, ...]


def _ci_state(runs: Sequence[CheckRunState]) -> CiState:
    """A finished run that did not succeed fails CI even while others still run; a skipped or
    neutral run is not a pass, as `ci_green` reads it."""
    if not runs:
        return "none"
    if any(run.status == "completed" and run.conclusion != "success" for run in runs):
        return "failing"
    if any(run.status != "completed" for run in runs):
        return "pending"
    return "passing"


async def gate_review_state(
    source: StateSource, ticket: Ticket, pull_request: PullRequestState
) -> GateReviewState:
    ci: CiState | None = None
    approved_by: tuple[str, ...] = ()
    changes_requested_by: tuple[str, ...] = ()
    try:
        ci = _ci_state(await source.check_runs(pull_request.head_sha))
    except Exception:
        logger.warning("gate CI lookup failed for ticket %s", ticket.id, exc_info=True)
    try:
        verdict = await source.pr_review_verdict(pull_request.number)
        approved_by = verdict.approvals_at(pull_request.head_sha)
        changes_requested_by = verdict.changes_requested
    except Exception:
        logger.warning("gate review lookup failed for ticket %s", ticket.id, exc_info=True)
    return GateReviewState(
        ci=ci, approved_by=approved_by, changes_requested_by=changes_requested_by
    )


async def observed_gate_pull_request(
    session: AsyncSession,
    ticket: Ticket,
    bindings: ProjectBindings,
    source: StateSource | None = None,
) -> PullRequestState | None:
    """`source` is the caller's snapshot, so a route that reads more of the same pull request
    lists them once."""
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
    source = source or bindings.snapshot(key)
    return find_pr(await source.pull_requests(), head, base)
