"""What a run is handed and has taken back by one owner, `worker/run_credentials.py`: its
code-host token alone, minted on the project's own forge, and released with the run at every
park and ending and for an orphaned launch. No Factorial token is minted (decision 112)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import SecretStr

from orchestrator.worker.run_credentials import grant_run_credentials, release_run_credentials
from orchestrator.worker.tick_context import Launch, Launches
from tests.reconcile_world import World, run_tick, step_runs

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

FORGE_SECRETS = {
    "GH_TOKEN": SecretStr("ghs_theRunsOwn"),
    "FACTORIAL_BOT_LOGIN": SecretStr("acme-factorial[bot]"),
}


class _Forge:
    """A forge that records each grant and release, its release failing when told to."""

    def __init__(self, *, release_fails: bool = False) -> None:
        self.granted: list[tuple[str, int, dict[str, str]]] = []
        self.released: list[tuple[str, int]] = []
        self.release_fails = release_fails

    async def grant_run_secrets(
        self, repo: str, run_id: int, *, now: datetime, permissions: dict[str, str]
    ) -> dict[str, SecretStr]:
        del now
        self.granted.append((repo, run_id, dict(permissions)))
        return dict(FORGE_SECRETS)

    async def release_run_credential(self, repo: str, run_id: int) -> None:
        self.released.append((repo, run_id))
        if self.release_fails:
            raise RuntimeError("the forge is down")


def _tick(forge: _Forge) -> Any:
    return SimpleNamespace(
        session=None,
        now=datetime(2026, 12, 1, 12, tzinfo=UTC),
        project=SimpleNamespace(github_repo="acme/app"),
        ticket=SimpleNamespace(id=1),
        host=lambda: SimpleNamespace(forge=forge),
    )


async def test_a_run_is_handed_its_code_host_credential_and_nothing_else() -> None:
    forge = _Forge()
    handed = await grant_run_credentials(
        _tick(forge), repo="acme/app", run_id=7, permissions={"issues": "write"}
    )
    assert handed == FORGE_SECRETS
    assert forge.granted == [("acme/app", 7, {"issues": "write"})]


async def test_a_forge_release_that_fails_is_logged_and_never_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A run's park or end must not fail because its code host could not take the token back."""
    forge = _Forge(release_fails=True)
    with caplog.at_level(logging.ERROR):
        await release_run_credentials(_tick(forge), 7)
    assert forge.released == [("acme/app", 7)]
    assert "could not release the run credential for run 7" in caplog.text


async def test_an_orphaned_launch_releases_its_code_host_credential(world: World) -> None:
    await run_tick(world)
    (run,) = await step_runs(world)
    for forge in (_Forge(), _Forge(release_fails=True)):
        launches = Launches()
        launches.record(
            Launch(
                adapter=world.adapter,
                runtime_run_id="never-committed",
                step_run_id=run.id,
                ticket_id=world.ticket_id,
                step=run.step_name,
                attempt=run.attempt,
                repo=world.repo,
                forge=cast("Any", forge),
            )
        )
        await launches.settle(world.sessions)
        assert forge.released == [(world.repo, run.id)]
    assert world.adapter.cancelled == ["never-committed", "never-committed"]
