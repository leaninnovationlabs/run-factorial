"""What a GitHub run is handed of its project's connection: a `GH_TOKEN` from the project's own
client and the project's bot login, and never a connection secret under its own name."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.config import AgentManifest
from orchestrator.db.models import StepRunStatus
from orchestrator.github import LABEL_EXIT
from orchestrator.github.client import GitHubClient, RunToken
from orchestrator.github.connection import CONNECTION_SECRETS, GitHubConnection
from orchestrator.github.host import GitHubForge
from orchestrator.secrets import store
from runtime.contract import RunStatus
from tests.reconcile_world import (
    MANIFEST,
    RESOLVED_AGENT,
    World,
    _build_world,
    add_label,
    interrupt_then_release,
    run_tick,
    step_runs,
    ticket_row,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

BOT = "acme-factorial[bot]"

#: An agent that declares every connection secret by name, as a hostile or careless manifest
#: could, beside a project secret of its own named `GITHUB_TOKEN`.
GREEDY_AGENT = replace(
    RESOLVED_AGENT,
    manifest=AgentManifest.model_validate(
        MANIFEST.model_dump(mode="json", by_alias=True)
        | {
            "secrets": [
                {"key": key}
                for key in sorted({"GH_TOKEN", "GITHUB_TOKEN", *CONNECTION_SECRETS})
            ]
        }
    ),
)


def _values(secrets: dict[str, SecretStr]) -> dict[str, str]:
    return {name: value.get_secret_value() for name, value in secrets.items()}


async def test_an_app_project_s_run_gets_a_minted_token_and_its_bot_login(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _build_world(maker, bot_login=BOT)

    await run_tick(world)

    (spec,) = world.adapter.spawns
    secrets = _values(dict(spec.secrets))
    assert secrets["GH_TOKEN"] == "ghs_faketoken"
    assert secrets["FACTORIAL_BOT_LOGIN"] == BOT
    assert [repo for repo, _ in world.minted] == [world.repo]


async def test_a_token_project_s_run_gets_the_stored_token_as_gh_token(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _build_world(maker, bot_login="octo-operator")
    connection = GitHubConnection(
        mode="token",
        app_id="",
        private_key=None,
        token=SecretStr("ghp_stored"),
        webhook_secret=None,
        bot_login="octo-operator",
        installations={},
    )
    world.use_github(client=GitHubClient(connection))

    await run_tick(world)

    (spec,) = world.adapter.spawns
    secrets = _values(dict(spec.secrets))
    assert secrets["GH_TOKEN"] == "ghp_stored"
    assert secrets["FACTORIAL_BOT_LOGIN"] == "octo-operator"
    assert not CONNECTION_SECRETS & secrets.keys()


async def test_connection_secrets_never_reach_a_run_under_their_own_names(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    world = await _build_world(maker, bot_login=BOT, resolved_agent=GREEDY_AGENT)
    async with world.sessions() as session:
        for key in CONNECTION_SECRETS:
            await store.put(session, world.project_id, key, f"stored-{key}")
        await store.put(session, world.project_id, "GITHUB_TOKEN", "the-project-s-own")

    await run_tick(world)
    await interrupt_then_release(world)
    await run_tick(world)

    (spec,) = world.adapter.spawns
    for handed in (dict(spec.secrets), world.adapter.resumed_secrets):
        secrets = _values(handed)
        assert not CONNECTION_SECRETS & secrets.keys()
        assert not any(value.startswith("stored-") for value in secrets.values())
        assert secrets["GH_TOKEN"] == "ghs_faketoken"
        assert secrets["GITHUB_TOKEN"] == "the-project-s-own"


class RevokingClient(GitHubClient):
    """An App client whose mints are numbered, expiring tokens and whose revokes are recorded."""

    def __init__(self, connection: GitHubConnection | None = None, *, fail: bool = False) -> None:
        super().__init__(connection)
        self.mints = 0
        self.revoked: list[str] = []
        self.fail = fail

    async def mint_run_token(self, repo: str, permissions: Mapping[str, str]) -> RunToken:
        if self.connection is not None:
            return await super().mint_run_token(repo, permissions)
        self.mints += 1
        expires = datetime.now(UTC) + timedelta(hours=1)
        return RunToken(token=SecretStr(f"ghs_{self.mints}"), expires_at=expires, repo=repo)

    async def revoke_run_token(self, token: SecretStr, *, repo: str) -> None:
        del repo
        if self.fail:
            raise RuntimeError("GitHub is down")
        self.revoked.append(token.get_secret_value())


async def _revoking_world(maker: async_sessionmaker[AsyncSession], **kwargs: Any) -> World:
    world = await _build_world(maker, bot_login=BOT)
    world.use_github(client=RevokingClient(**kwargs))
    return world


def _revoked(world: World) -> list[str]:
    client = world.project_github.client
    assert isinstance(client, RevokingClient)
    return client.revoked


async def test_an_accepted_run_revokes_its_token(maker: async_sessionmaker[AsyncSession]) -> None:
    world = await _revoking_world(maker)
    await run_tick(world)
    world.github.deliver_spec(world.issue_number)
    world.adapter.complete(RunStatus.SUCCEEDED, summary="done")

    await run_tick(world)

    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.SUCCEEDED
    assert _revoked(world) == ["ghs_1"]


async def test_a_failed_run_revokes_its_token(maker: async_sessionmaker[AsyncSession]) -> None:
    world = await _revoking_world(maker)
    await run_tick(world)
    world.adapter.complete(RunStatus.SUCCEEDED, summary="claims a branch it never pushed")

    await run_tick(world)

    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.FAILED
    assert _revoked(world) == ["ghs_1"]


async def test_a_cancelled_run_revokes_its_token(maker: async_sessionmaker[AsyncSession]) -> None:
    world = await _revoking_world(maker)
    await run_tick(world)
    add_label(world, LABEL_EXIT)

    await run_tick(world)

    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.CANCELLED
    assert _revoked(world) == ["ghs_1"]


async def test_a_park_revokes_its_token_and_the_resume_mints_a_fresh_one(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _revoking_world(maker)
    await run_tick(world)
    await interrupt_then_release(world)
    assert _revoked(world) == ["ghs_1"]

    await run_tick(world)

    assert world.adapter.resumed_secrets["GH_TOKEN"].get_secret_value() == "ghs_2"
    assert _revoked(world) == ["ghs_1"]


async def test_a_revoke_failure_does_not_hold_up_the_run_s_end(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _revoking_world(maker, fail=True)
    await run_tick(world)
    world.github.deliver_spec(world.issue_number)
    world.adapter.complete(RunStatus.SUCCEEDED, summary="done")

    await run_tick(world)

    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.SUCCEEDED
    assert (await ticket_row(world)).current_step == "spec_gate"


def _forge(client: GitHubClient) -> GitHubForge:
    bundle: Any = type("Bundle", (), {"client": client, "bot_login": BOT})()
    return GitHubForge(bundle)


async def test_a_renewal_revokes_the_token_it_replaces() -> None:
    client = RevokingClient()
    forge = _forge(client)
    now = datetime.now(UTC)

    await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})
    renewed = await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})

    assert renewed["GH_TOKEN"].get_secret_value() == "ghs_2"
    assert client.revoked == ["ghs_1"]
    await forge.release_run_credential("acme/app", 7)
    assert client.revoked == ["ghs_1", "ghs_2"]


async def test_a_token_project_s_stored_token_is_never_revoked() -> None:
    client = RevokingClient(
        GitHubConnection(
            mode="token",
            app_id="",
            private_key=None,
            token=SecretStr("ghp_stored"),
            webhook_secret=None,
            bot_login="octo-operator",
            installations={},
        )
    )
    forge = _forge(client)
    now = datetime.now(UTC)

    await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})
    await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})
    await forge.release_run_credential("acme/app", 7)

    assert client.revoked == []


async def test_a_revoke_failure_does_not_fail_the_renewal_that_replaced_it() -> None:
    forge = _forge(RevokingClient(fail=True))
    now = datetime.now(UTC)

    await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})
    renewed = await forge.grant_run_secrets("acme/app", 7, now=now, permissions={})

    assert renewed["GH_TOKEN"].get_secret_value() == "ghs_2"


async def test_a_run_held_under_one_spelling_of_its_repo_is_released_under_another() -> None:
    client = RevokingClient()
    forge = _forge(client)

    await forge.grant_run_secrets("Acme/App", 7, now=datetime.now(UTC), permissions={})
    await forge.release_run_credential("acme/app", 7)

    assert client.revoked == ["ghs_1"]


async def test_the_sweep_revokes_the_repo_s_held_runs_that_are_not_live() -> None:
    client = RevokingClient()
    forge = _forge(client)
    now = datetime.now(UTC)
    for repo, run_id in (("acme/app", 7), ("acme/app", 8), ("acme/other", 9)):
        await forge.grant_run_secrets(repo, run_id, now=now, permissions={})

    swept = await forge.sweep_run_credentials("Acme/App", active_run_ids=frozenset({7}))

    assert (swept, client.revoked) == (1, ["ghs_2"])
    await forge.release_run_credential("acme/app", 7)
    assert client.revoked == ["ghs_2", "ghs_1"]
