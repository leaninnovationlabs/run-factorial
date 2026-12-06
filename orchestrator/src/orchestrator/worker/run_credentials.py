"""The one owner of the credential a run is handed: its code-host token, minted on the project's
own forge and released with the run, so no site that ends or parks a run can forget it."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import SecretStr

if TYPE_CHECKING:
    # Type-only: this module imports nothing from the worker package at run time, so any module
    # there, `tick_context` included, may import it.
    from orchestrator.worker.tick_context import Launch, _Tick

logger = logging.getLogger(__name__)


async def grant_run_credentials(
    tick: _Tick, *, repo: str, run_id: int, permissions: Mapping[str, str]
) -> dict[str, SecretStr]:
    """The forge's credentials for the run, scoped to this agent's permission request (design.md
    §7.1). A resume mints a NEW one rather than reusing the run's original: that token was scoped
    for an hour at spawn and the ticket may have sat parked past it."""
    return dict(
        await tick.host().forge.grant_run_secrets(
            repo, run_id, now=tick.now, permissions=permissions
        )
    )


async def release_run_credentials(tick: _Tick, run_id: int) -> None:
    """Release the credential the forge minted for the run (a GitHub App token is revoked, a
    GitLab project token deleted). A failure is logged, never raised."""
    try:
        await tick.host().forge.release_run_credential(tick.project.github_repo, run_id)
    except Exception:
        logger.exception(
            "ticket %s: could not release the run credential for run %s",
            tick.ticket.id,
            run_id,
        )


async def release_orphan(launch: Launch) -> None:
    """`release_run_credentials` for a launch its pass did not commit. Never raises."""
    if launch.forge is None:
        return
    try:
        await launch.forge.release_run_credential(launch.repo, launch.step_run_id)
    except Exception:
        logger.exception(
            "ticket id=%s: could not release the run credential for run %s",
            launch.ticket_id,
            launch.step_run_id,
        )
