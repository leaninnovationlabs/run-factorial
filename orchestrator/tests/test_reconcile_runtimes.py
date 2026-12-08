"""`runtime: <slug>` on a process (the runtime registry, design.md §7.5's shape for
substrates): the worker spawns on the operator-defined Runtime the pinned snapshot names,
every later verb reaches the SAME adapter instance, the runtime's credentials ride the RunSpec,
and every refusal is permanent — an operator must act, and a retry would only re-read the same
snapshot. A process without the key is byte-for-byte the pre-registry path; the routing tests
in `test_reconcile_agents.py` stay its proof.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.bindings import Bindings, ProjectBindings
from orchestrator.adapters.keys import NUMERIC_KEYS
from orchestrator.adapters.registry import TrackerEntry
from orchestrator.config import AgentManifest
from orchestrator.db.models import (
    Project,
    Runtime,
    StepRunStatus,
    TicketStatus,
)
from orchestrator.events import EventType, append
from orchestrator.factorial.sandbox_team import SandboxTeam
from orchestrator.github import LABEL_BLOCKED, LABEL_EXIT, LABEL_INTERRUPTED
from orchestrator.gitlab.host import GitLabForge, GitLabTracker
from orchestrator.secrets import store
from orchestrator.secrets.crypto import DecryptionError
from orchestrator.settings import GitHubAppSettings, ManagedSandbox
from orchestrator.worker import agent_steps as agent_steps_module
from orchestrator.worker import run_spec as run_spec_module
from orchestrator.worker import runtime_adapters as runtime_adapters_module
from orchestrator.worker.context import HOST_REFUSED, SessionPolicy, production_deps
from orchestrator.worker.inputs import run_secrets
from orchestrator.worker.loop import _log_spawn_refusals  # pyright: ignore[reportPrivateUsage]
from orchestrator.worker.runtime_adapters import (
    RuntimeAdapters,
    RuntimeRefused,
    registry_build,
)
from runtime.contract import AdapterUnavailable, SecretRoute
from runtime.ticket_command import TICKET_ENV
from tests.api_harness import TOKEN, build_app, client_for, make_settings
from tests.reconcile_world import (
    MANIFEST,
    RESOLVED_AGENT,
    FakeAdapter,
    World,
    _build_world,
    _process_on_runtime,
    _runtime_slug,
    event_rows,
    event_types,
    interactive_world,
    interrupt_then_release,
    remove_label,
    run_tick,
    step_runs,
    ticket_row,
)
from tests.tracker_entries import SilentWebhook, registered


def postgres(test: Any) -> Any:
    """Every worker test here needs the database, on the session loop its fixtures live on;
    the cache tests above the worker section need neither."""
    return pytest.mark.asyncio(loop_scope="session")(pytest.mark.postgres(test))


CODEX_MANIFEST = AgentManifest.model_validate(
    MANIFEST.model_dump(mode="json", by_alias=True)
    | {"runtime": {"kind": "codex"}, "model": "gpt-5.1-codex"}
)
CODEX_AGENT = replace(RESOLVED_AGENT, manifest=CODEX_MANIFEST)


# ------------------------------------------------------------------------- the cache itself


def _row(rt: str, *, id: int = 7, slug: str = "team") -> Runtime:
    return Runtime(id=id, slug=slug, name=slug, type=rt)


def test_the_cache_hands_back_one_instance_per_runtime() -> None:
    """Adapters hold supervisors and children, so the one that spawned a run must be the one
    every later verb reaches — a second build for the same row would be a stranger to it."""
    built: list[tuple[int, str]] = []

    def build(row: Runtime, kind: str) -> Any:
        built.append((row.id, kind))
        return FakeAdapter()

    adapters = RuntimeAdapters(build=build)
    row = _row("codex_api")

    first = adapters.for_runtime(row)
    assert adapters.for_runtime(row) is first
    assert adapters.for_runtime(_row("codex_api", id=7, slug="team")) is first  # by id
    assert adapters.cached(7, "codex_cli") is first
    assert adapters.cached(8, "codex_cli") is None
    assert adapters.for_runtime(_row("claude_api", id=8, slug="other")) is not first
    assert built == [(7, "codex_cli"), (8, "claude_cli")]


def test_a_run_keeps_the_kind_it_was_spawned_on() -> None:
    """A row's details can change which kind it builds. A run spawned before the change must
    keep reaching the instance of its own kind — the other one never heard of it."""
    adapters = RuntimeAdapters(build=lambda row, kind: FakeAdapter())
    row = _row("claude_api")

    spawned_on = adapters.for_runtime(row, "claude_cli")

    assert adapters.for_runtime(row, "claude_e2b") is not spawned_on
    assert adapters.for_runtime(row, "claude_cli") is spawned_on


class _Sandboxed(FakeAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.workspaces: list[tuple[str | None, str | None]] = []

    def use_workspace(self, *, api_key: SecretStr | None, template: str | None = None) -> None:
        self.workspaces.append((api_key.get_secret_value() if api_key else None, template))


def test_an_e2b_runtime_spawns_into_its_own_team_on_the_one_instance() -> None:
    """The instance is re-pointed, never rebuilt: a second one would adopt the first's live
    runs. A key removed is removed: the adapter must not go on spawning into the old team."""
    built: list[_Sandboxed] = []
    adapters = RuntimeAdapters(build=lambda row, kind: built.append(_Sandboxed()) or built[-1])
    row = Runtime(
        id=9,
        slug="team-b",
        name="team-b",
        type="claude_api",
        details={"isolation": "e2b", "template": "factorial-claude:1234"},
    )

    team = SandboxTeam(SecretStr("e2b_team_b"), "factorial-claude:1234", managed=False)
    first = adapters.for_runtime(row, team=team, repoint=True)
    again = adapters.for_runtime(row, team=replace(team, api_key=None), repoint=True)

    assert again is first and built == [first]
    assert built[0].workspaces == [
        ("e2b_team_b", "factorial-claude:1234"),
        (None, "factorial-claude:1234"),
    ]


def test_a_not_implemented_type_is_refused_before_anything_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every type is built today, so the set is empty; the mechanism stays for the next type
    that reaches the vocabulary before its adapter does, and is exercised by filling it."""
    monkeypatch.setattr(
        runtime_adapters_module, "NOT_IMPLEMENTED_TYPES", frozenset({"claude_subscription"})
    )

    def build(row: Runtime, kind: str) -> Any:
        raise AssertionError("must not build a runtime the worker cannot run")

    adapters = RuntimeAdapters(build=build)
    with pytest.raises(RuntimeRefused, match=r"claude_subscription, which Factorial can't run yet"):
        adapters.for_runtime(_row("claude_subscription"))
    assert adapters.cached(7, "claude_cli") is None


@pytest.mark.parametrize(
    ("rt", "kind", "auth_mode"),
    [
        ("codex_api", "codex_cli", "api_key"),
        ("codex_subscription", "codex_cli", "subscription"),
        ("codex_bedrock", "codex_cli", "bedrock"),
        ("claude_api", "claude_cli", "api_key"),
        ("claude_subscription", "claude_cli", "subscription"),
    ],
)
def test_the_registry_build_constructs_each_type_on_its_family_kind(
    rt: str, kind: str, auth_mode: str
) -> None:
    """`create_adapter(registry_kind, **adapter_options(kind), auth_mode=...)`: the deployment's
    own per-kind options, then the row's auth mode on top — both adapters take the keyword, and
    the row's type is what decides it, never the deployment's default."""
    created: list[tuple[str, dict[str, Any]]] = []

    def create(kind_arg: str, **options: Any) -> Any:
        created.append((kind_arg, options))
        return FakeAdapter()

    build = registry_build(
        lambda kind_arg: {"binary": f"/bin/{kind_arg}", "auth_mode": "deployment-default"},
        create=create,
    )
    build(_row(rt), kind)

    ((built_kind, options),) = created
    assert built_kind == kind
    assert options["binary"] == f"/bin/{kind}"
    assert options["auth_mode"] == auth_mode


# ------------------------------------------------------------------------------ the worker


async def _codex_world(
    maker: async_sessionmaker[AsyncSession],
    *,
    rt: str = "codex_subscription",
    agent: Any = CODEX_AGENT,
) -> tuple[World, FakeAdapter, str]:
    slug = _runtime_slug()
    adapter = FakeAdapter()
    world = await _build_world(
        maker,
        resolved_agent=agent,
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={slug: (rt, adapter)},
    )
    return world, adapter, slug


async def _runtime_id(world: World, slug: str) -> int:
    async with world.sessions() as session:
        return (await session.execute(select(Runtime.id).where(Runtime.slug == slug))).scalar_one()


async def _spawned(world: World) -> dict[str, Any]:
    (event,) = [e for e in await event_rows(world) if e.type == EventType.AGENT_SPAWNED]
    return dict(event.details)


@postgres
async def test_a_runtime_slug_spawns_on_that_runtimes_adapter(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """The row is what the snapshot's slug resolves to: its adapter spawns, the run is stamped
    with its id, and the spawn event names the slug and type beside the executing kind."""
    world, adapter, slug = await _codex_world(maker)

    await run_tick(world)

    assert len(adapter.spawns) == 1
    assert world.adapter.spawns == []
    (run,) = await step_runs(world)
    assert run.runtime_id == await _runtime_id(world, slug)
    assert run.runtime_kind == "codex"
    spawned = await _spawned(world)
    assert spawned["runtime"] == "codex_cli"
    assert spawned["runtime_slug"] == slug
    assert spawned["runtime_type"] == "codex_subscription"


@postgres
async def test_poll_interrupt_and_resume_follow_the_run_to_its_runtime(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Every post-spawn verb is keyed off the persisted `step_run.runtime_id`, never the
    declared-kind route the same manifest would otherwise take."""
    world, adapter, _slug = await _codex_world(maker)
    await run_tick(world)  # spawn
    (run,) = await step_runs(world)

    await run_tick(world)  # poll
    assert adapter.status_calls == [run.runtime_run_id]
    assert world.adapter.status_calls == []

    async with world.sessions() as session:
        await append(
            session,
            type=EventType.INTERRUPT_REQUESTED,
            project_id=world.project_id,
            ticket_id=world.ticket_id,
            step_run_id=run.id,
            requested_via="dashboard",
        )
    await run_tick(world)  # interrupt
    assert adapter.interrupted == [run.runtime_run_id]
    assert world.adapter.interrupted == []
    assert (await ticket_row(world)).status == TicketStatus.BLOCKED

    world.github.issue = replace(
        world.github.issue, labels=world.github.issue.labels - {LABEL_INTERRUPTED}
    )
    await run_tick(world)  # resume
    assert [rid for rid, _turn in adapter.resumed] == [run.runtime_run_id]
    assert world.adapter.resumed == []
    (row,) = await step_runs(world)
    assert row.status == StepRunStatus.RUNNING


@postgres
async def test_an_exit_cancels_the_run_on_its_runtime(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world, adapter, _slug = await _codex_world(maker)
    await run_tick(world)
    (run,) = await step_runs(world)

    world.github.issue = replace(
        world.github.issue, labels=world.github.issue.labels | {LABEL_EXIT}
    )
    await run_tick(world)

    assert adapter.cancelled == [run.runtime_run_id]
    assert world.adapter.cancelled == []
    (row,) = await step_runs(world)
    assert row.status == StepRunStatus.CANCELLED


@postgres
async def test_a_cold_cache_rebuilds_from_the_persisted_runtime_id(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A worker restart empties the cache; the next poll loads the row by the run's own
    `runtime_id` and builds the same runtime's adapter — the run does not fall back to the
    declared-kind route, whose substrate has never heard of its run id."""
    world, adapter, slug = await _codex_world(maker)
    await run_tick(world)
    (run,) = await step_runs(world)

    rebuilt: list[str] = []

    def build(row: Runtime, kind: str) -> Any:
        rebuilt.append(row.slug)
        return adapter

    world.deps = replace(world.deps, runtime_adapters=RuntimeAdapters(build=build))
    await run_tick(world)

    assert rebuilt == [slug]
    assert adapter.status_calls == [run.runtime_run_id]
    assert world.adapter.status_calls == []


async def _assert_refused_permanently(world: World, adapter: FakeAdapter, *needles: str) -> None:
    """One FAILED row, escalated on the tick that refused it, nothing spawned anywhere, and no
    retry owed — the second tick, past the backoff, starts nothing."""
    (run,) = await step_runs(world)
    assert run.status == StepRunStatus.FAILED
    assert run.runtime_run_id is None
    assert run.failure_reason is not None
    assert run.failure_reason.startswith("misconfiguration: ")
    for needle in needles:
        assert needle in run.failure_reason, (needle, run.failure_reason)
    assert adapter.spawns == []
    assert world.adapter.spawns == []
    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    types = await event_types(world)
    assert EventType.ESCALATED in types
    assert EventType.RETRY_SCHEDULED not in types
    (escalated,) = [e for e in await event_rows(world) if e.type == EventType.ESCALATED]
    assert escalated.details["permanent"] is True

    world.clock.advance(timedelta(minutes=11))
    await run_tick(world)
    assert len(await step_runs(world)) == 1


@postgres
async def test_a_slug_with_no_runtime_row_is_permanent(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """The snapshot names a runtime an operator never created (or has since deleted). A retry
    re-reads the same pinned snapshot, so it can only delay the escalation."""
    slug = _runtime_slug()
    adapter = FakeAdapter()
    world = await _build_world(
        maker,
        resolved_agent=CODEX_AGENT,
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={},
    )

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, slug, "which doesn't exist")


@postgres
async def test_a_not_implemented_type_is_permanent(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The set is empty today (see the cache test above); filled here to keep the refusal's
    shape — permanent, escalated, nothing minted — under test for the next unbuilt type."""
    monkeypatch.setattr(
        runtime_adapters_module, "NOT_IMPLEMENTED_TYPES", frozenset({"claude_subscription"})
    )
    claude_manifest = AgentManifest.model_validate(
        MANIFEST.model_dump(mode="json", by_alias=True) | {"runtime": {"kind": "claude_managed"}}
    )
    world, adapter, slug = await _codex_world(
        maker, rt="claude_subscription", agent=replace(RESOLVED_AGENT, manifest=claude_manifest)
    )

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, slug, "which Factorial can't run yet")
    assert world.minted == []


@postgres
async def test_runtime_credentials_ride_the_run_spec_and_win_over_project_secrets(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """The subscription bundle lives on the runtime under `CODEX_AUTH_JSON` (the key the adapter
    already reads). Every runtime credential is injected, and one sharing a name with a project
    secret wins: the runtime is the more specific owner of a credential shaped for its adapter.
    The minted `GH_TOKEN` is untouched — that channel stays the orchestrator's (S7)."""
    world, adapter, slug = await _codex_world(maker)
    runtime_id = await _runtime_id(world, slug)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "PRODUCT_DOCS_TOKEN", "from-the-project")
        await store.put_for_runtime(session, runtime_id, "CODEX_AUTH_JSON", '{"tokens": 1}')
        await store.put_for_runtime(session, runtime_id, "PRODUCT_DOCS_TOKEN", "from-the-runtime")
        await store.put_for_runtime(session, runtime_id, "E2B_API_KEY", "e2b_never_a_run_secret")

    await run_tick(world)

    (spec,) = adapter.spawns
    secrets = {name: value.get_secret_value() for name, value in spec.secrets.items()}
    assert secrets["CODEX_AUTH_JSON"] == '{"tokens": 1}'
    assert secrets["PRODUCT_DOCS_TOKEN"] == "from-the-runtime"
    assert secrets["GH_TOKEN"] == "ghs_faketoken"
    # The E2B key is the adapter's client credential; a run's secrets are rendered for the agent.
    assert "e2b_never_a_run_secret" not in secrets.values()


@postgres
async def test_a_resume_carries_the_runtime_credentials_too(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """A resume mints a fresh `GH_TOKEN` because the old one may have expired while the ticket
    sat parked; the runtime's own credentials are re-read for the same reason."""
    world, adapter, slug = await _codex_world(maker)
    runtime_id = await _runtime_id(world, slug)
    async with world.sessions() as session:
        await store.put_for_runtime(session, runtime_id, "CODEX_AUTH_JSON", '{"tokens": 2}')
    await run_tick(world)
    (run,) = await step_runs(world)
    async with world.sessions() as session:
        await append(
            session,
            type=EventType.INTERRUPT_REQUESTED,
            project_id=world.project_id,
            ticket_id=world.ticket_id,
            step_run_id=run.id,
            requested_via="dashboard",
        )
    await run_tick(world)
    world.github.issue = replace(
        world.github.issue, labels=world.github.issue.labels - {LABEL_INTERRUPTED}
    )

    await run_tick(world)

    assert adapter.resumed_secrets["CODEX_AUTH_JSON"].get_secret_value() == '{"tokens": 2}'


CODEX_KEY_MANIFEST = AgentManifest.model_validate(
    CODEX_MANIFEST.model_dump(mode="json", by_alias=True)
    | {"secrets": [{"key": "OPENAI_API_KEY"}, {"key": "GH_TOKEN"}]}
)
CODEX_KEY_AGENT = replace(RESOLVED_AGENT, manifest=CODEX_KEY_MANIFEST)


@postgres
async def test_a_bound_runtime_is_the_sole_owner_of_its_vendor_key(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """When the process names a runtime, that runtime's credential is the only source of the
    vendor key its type names: a project secret of the same name is not even read, however the
    manifest declares it (decision 36). Every other declared key still comes from the project."""
    world, adapter, slug = await _codex_world(maker, rt="codex_api", agent=CODEX_KEY_AGENT)
    runtime_id = await _runtime_id(world, slug)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "OPENAI_API_KEY", "project-copy")
        await store.put(session, world.project_id, "PRODUCT_DOCS_TOKEN", "from-the-project")
        await store.put_for_runtime(session, runtime_id, "OPENAI_API_KEY", "runtime-copy")

    await run_tick(world)

    (spec,) = adapter.spawns
    secrets = {name: value.get_secret_value() for name, value in spec.secrets.items()}
    assert secrets["OPENAI_API_KEY"] == "runtime-copy"
    assert secrets["PRODUCT_DOCS_TOKEN"] == "from-the-project"


@postgres
async def test_a_bound_runtime_without_its_key_leaves_the_project_copy_unread(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """The project's copy is not a fallback: with the runtime holding nothing, the key is absent
    from the spawn AND from a later resume — both go through `run_secrets`, and the adapter's
    refusal is what tells the operator to store it on the Runtime page."""
    world, adapter, _ = await _codex_world(maker, rt="codex_api", agent=CODEX_KEY_AGENT)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "OPENAI_API_KEY", "project-copy")

    await run_tick(world)

    (spec,) = adapter.spawns
    assert "OPENAI_API_KEY" not in spec.secrets
    assert "GH_TOKEN" in spec.secrets

    await interrupt_then_release(world)
    await run_tick(world)

    assert "OPENAI_API_KEY" not in adapter.resumed_secrets
    assert "GH_TOKEN" in adapter.resumed_secrets


@postgres
async def test_a_process_naming_no_runtime_still_reads_the_project_store(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """The default path, byte for byte: no runtime row, so nothing is subtracted."""
    world = await _build_world(maker, resolved_agent=CODEX_KEY_AGENT)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "OPENAI_API_KEY", "project-copy")

    await run_tick(world)

    (spec,) = world.adapter.spawns
    assert spec.secrets["OPENAI_API_KEY"].get_secret_value() == "project-copy"


@postgres
# --------------------------------------------------------------------------- E2B isolation


async def _on_e2b(
    world: World,
    slug: str,
    *,
    permit: bool,
    egress: object = None,
    template: str = "",
    managed: bool = False,
) -> None:
    """Move the runtime into a sandbox, and set what the project's operator permits."""
    async with world.sessions() as session:
        row = (await session.execute(select(Runtime).where(Runtime.slug == slug))).scalar_one()
        row.details = {
            "isolation": "e2b",
            **({"template": template} if template else {}),
            **({"sandbox_key": "managed"} if managed else {}),
        }
        project = await session.get(Project, world.project_id)
        assert project is not None
        settings = dict(project.settings)
        if permit:
            settings["runtime_allowlist"] = [slug]
        if egress is not None:
            settings["egress_allowlist"] = egress
        project.settings = settings
        await session.commit()


@postgres
async def test_an_e2b_runtime_the_project_does_not_permit_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """The repo selects, the operator permits: a `.factorial/` commit alone cannot send a
    project's code to a third party."""
    world, adapter, slug = await _codex_world(maker, rt="codex_api")
    await _on_e2b(world, slug, permit=False)

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, slug, "permit it under Permits")


@postgres
async def test_a_permitted_e2b_runtime_spawns_on_its_sandbox_kind_with_the_projects_egress(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    pin = "factorial-codex-0-159-0:0f1e2d3c-0000-4000-8000-000000000001"
    world, adapter, slug = await _codex_world(maker, rt="codex_api")
    await _on_e2b(world, slug, permit=True, egress=["registry.npmjs.org"], template=pin)

    await run_tick(world)

    (spec,) = adapter.spawns
    assert spec.egress == ("registry.npmjs.org",)
    spawned = await _spawned(world)
    assert spawned["runtime"] == "codex_e2b"
    assert spawned["template"] == pin, "the build, and so the CLI version, this run booted"
    assert spawned["cli_pin"] == pin


@postgres
async def test_an_e2b_key_that_does_not_decrypt_fails_the_attempt_permanently(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read before the attempt's row exists, the key's failure must still fail that attempt and
    escalate: raised there, every tick would roll back and the ticket loop to quarantine."""

    async def undecryptable(*_: object) -> SecretStr:
        raise DecryptionError("the blob did not authenticate")

    monkeypatch.setattr(run_spec_module, "workspace_key", undecryptable)
    world, adapter, slug = await _codex_world(maker, rt="codex_api")
    await _on_e2b(world, slug, permit=True, template="factorial-codex-0-159-0:pin")

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, "did not authenticate")


@postgres
async def test_a_malformed_egress_allowlist_is_refused_not_ignored(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world, adapter, slug = await _codex_world(maker, rt="codex_api")
    await _on_e2b(world, slug, permit=True, egress=["https://registry.npmjs.org/"])

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, "egress_allowlist")


MANAGED_KEY = "e2b_managed_pool_never_shown"
CODEX_BUILD = "factorial-codex:00000000-0000-4000-8000-000000000002"


async def _managed_world(
    maker: async_sessionmaker[AsyncSession], managed: ManagedSandbox, *, stale: str | None = None
) -> tuple[World, _Sandboxed, str]:
    """A codex runtime on the managed key, holding `stale` as a stored E2B key it must ignore."""
    slug = _runtime_slug()
    adapter = _Sandboxed()
    world = await _build_world(
        maker,
        resolved_agent=CODEX_AGENT,
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={slug: ("codex_api", adapter)},
    )
    world.deps = replace(world.deps, managed_sandbox=managed)
    await _on_e2b(world, slug, permit=True, managed=True)
    if stale is not None:
        async with world.sessions() as session:
            await store.put_for_runtime(
                session, await _runtime_id(world, slug), "E2B_API_KEY", stale
            )
            await session.commit()
    return world, adapter, slug


@postgres
async def test_a_managed_runtime_spawns_on_the_deployments_key_which_nothing_records(
    maker: async_sessionmaker[AsyncSession], master_key: None, async_session: AsyncSession
) -> None:
    """The key reaches the adapter's client and nowhere else: not the run, not an event, not
    an API read of the runtime, from an API that holds the key."""
    managed = ManagedSandbox(api_key=SecretStr(MANAGED_KEY), templates={"codex": CODEX_BUILD})
    world, adapter, slug = await _managed_world(maker, managed, stale="e2b_stale_own_key")
    runtime_id = await _runtime_id(world, slug)
    async with world.sessions() as session:
        await store.put_for_runtime(session, runtime_id, "OPENAI_API_KEY", "sk-model-key")
        await session.commit()

    await run_tick(world)

    (spec,) = adapter.spawns
    assert adapter.workspaces[-1] == (MANAGED_KEY, CODEX_BUILD)
    async with world.sessions() as session:
        project = await session.get(Project, world.project_id)
        assert project is not None
        assert spec.organization == project.organization_slug
    assert MANAGED_KEY not in [value.get_secret_value() for value in spec.secrets.values()]
    assert (await _spawned(world))["template"] == CODEX_BUILD
    for event in await event_rows(world):
        assert MANAGED_KEY not in json.dumps(event.details, default=str), event.type
    async with client_for(build_app(make_settings(managed=managed), async_session)) as client:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        reads = {
            path: await client.get(path, headers=auth)
            for path in (
                f"/api/runtimes/{runtime_id}",
                "/api/orgs/default/runtimes",
                f"/api/runtimes/{runtime_id}/credentials",
                f"/api/projects/{world.project_id}",
            )
        }
    for path, read in reads.items():
        assert read.status_code == 200, (path, read.text)
        assert MANAGED_KEY not in read.text, path
    (item,) = [
        row for row in reads[f"/api/projects/{world.project_id}"].json()["readiness"]
        if row["key"] == "runtime"
    ]
    assert item["state"] == "ok", item


@postgres
@pytest.mark.parametrize(
    ("managed", "says"),
    [
        (
            ManagedSandbox(api_key=SecretStr(MANAGED_KEY), templates={}),
            "The Factorial Managed Key no longer covers runtime",
        ),
        (ManagedSandbox(), "The Factorial Managed Key is not available on this deployment"),
    ],
    ids=["no-template", "no-key"],
)
async def test_a_managed_row_whose_template_is_gone_refuses_a_new_spawn_with_words(
    maker: async_sessionmaker[AsyncSession], master_key: None, managed: ManagedSandbox, says: str
) -> None:
    """Refused for good, as an own runtime with no key or no template is, and never on the key
    the row still stores."""
    world, adapter, _ = await _managed_world(maker, managed, stale="e2b_stale_own_key")

    await run_tick(world)

    await _assert_refused_permanently(world, adapter, says, "own E2B key")
    assert all(key != "e2b_stale_own_key" for key, _ in adapter.workspaces)


RAILWAY_MANIFEST = AgentManifest.model_validate(
    CODEX_MANIFEST.model_dump(mode="json", by_alias=True)
    | {
        "secrets": [
            {"key": "GH_TOKEN"},
            {"key": "OPENAI_API_KEY"},
            {"key": "RAILWAY_TOKEN_X"},
            {"key": "DB_PASSWORD"},
            {"key": "GITLAB_TOKEN"},
        ]
    }
)
GITLAB_MANIFEST = AgentManifest.model_validate(
    CODEX_MANIFEST.model_dump(mode="json", by_alias=True)
    | {"secrets": [{"key": k} for k in ("DB_PASSWORD", "GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET")]}
)
RAILWAY_ROUTE = SecretRoute(
    name="RAILWAY_TOKEN_X", host="backboard.railway.com", header="project-access-token"
)


async def _delivering_world(
    maker: async_sessionmaker[AsyncSession],
    *,
    sandbox: bool,
    manifest: AgentManifest = RAILWAY_MANIFEST,
) -> tuple[World, FakeAdapter]:
    """A routed key, an exposed key, and three keys that are never the project's to deliver: a
    GitLab run's `GITLAB_TOKEN` is the minted project token, like `GH_TOKEN`."""
    slug = _runtime_slug()
    adapter = FakeAdapter()
    world = await _build_world(
        maker,
        resolved_agent=replace(RESOLVED_AGENT, manifest=manifest),
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={slug: ("codex_api", adapter)},
    )
    if sandbox:
        await _on_e2b(world, slug, permit=True, egress=["backboard.railway.com"])
    header = store.Delivery(
        mode="header", host=RAILWAY_ROUTE.host, header=RAILWAY_ROUTE.header
    )
    async with world.sessions() as session:
        await store.put(session, world.project_id, "RAILWAY_TOKEN_X", "rw-value", header)
        # No choice: a secret is an environment variable unless the operator chose a header.
        await store.put(session, world.project_id, "DB_PASSWORD", "db-value")
        await store.put(session, world.project_id, "GH_TOKEN", "stale")
        await store.put(session, world.project_id, "GITLAB_TOKEN", "pat")
        await store.put(session, world.project_id, "OPENAI_API_KEY", "copy")
    return world, adapter


@postgres
async def test_a_sandbox_run_carries_each_project_secrets_chosen_delivery(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    world, adapter = await _delivering_world(maker, sandbox=True)

    await run_tick(world)

    (spec,) = adapter.spawns
    assert spec.secret_routes == (RAILWAY_ROUTE,)
    assert spec.secret_env == ("DB_PASSWORD",), "never the minted token or the runtime's key"


@postgres
async def test_a_host_run_carries_no_sandbox_delivery(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    world, adapter = await _delivering_world(maker, sandbox=False)

    await run_tick(world)

    (spec,) = adapter.spawns
    assert spec.secret_routes == () and spec.secret_env == ()
    assert spec.secrets["DB_PASSWORD"].get_secret_value() == "db-value"
    # A GitHub project's own, which its agent may use against a GitLab registry.
    assert spec.secrets["GITLAB_TOKEN"].get_secret_value() == "pat"


_RAILWAY = RAILWAY_MANIFEST.model_dump(mode="json", by_alias=True)

#: Declares every ticket value, so nothing but `sandbox_delivery`'s own keys keeps a sandbox
#: from routing or exposing one as a project secret.
TICKET_NAMING_MANIFEST = AgentManifest.model_validate(
    _RAILWAY
    | {"secrets": [*_RAILWAY["secrets"], *({"key": key} for key in sorted(TICKET_ENV))]}
)


@postgres
async def test_a_sandbox_never_delivers_a_ticket_value_as_a_project_secret(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """The ticket values reach the agent's environment as the worker's own: no operator route
    puts one on a header, and none is exposed as a project secret."""
    world, adapter = await _delivering_world(
        maker, sandbox=True, manifest=TICKET_NAMING_MANIFEST
    )
    header = store.Delivery(mode="header", host=RAILWAY_ROUTE.host, header="x-ticket-path")
    async with world.sessions() as session:
        await store.put(session, world.project_id, "FACTORIAL_TICKET_PATH", "none", header)
        await store.put(session, world.project_id, "FACTORIAL_TICKET_KEY", "99")

    await run_tick(world)

    (spec,) = adapter.spawns
    assert spec.secret_routes == (RAILWAY_ROUTE,)
    assert spec.secret_env == ("DB_PASSWORD",)
    assert spec.secrets["FACTORIAL_TICKET_PATH"].get_secret_value() == "forge"
    assert spec.secrets["FACTORIAL_TICKET_KEY"].get_secret_value() == "12"


#: Declares the tracker's credentials, so nothing but the withholding keeps them from a run.
CHIME_MANIFEST = AgentManifest.model_validate(
    _RAILWAY
    | {
        "secrets": [
            *_RAILWAY["secrets"],
            {"key": "CHIME_TOKEN"},
            {"key": "CHIME_WEBHOOK_SECRET"},
        ]
    }
)
#: A tracker whose webhook verifies with one of its credentials.
CHIME_HOOKED = TrackerEntry(
    kind="chime",
    name="Chime",
    keys=NUMERIC_KEYS,
    code_host=False,
    connection="chime",
    build=lambda _connection: cast("Any", None),
    failure=lambda _exc: None,
    webhook=SilentWebhook(),
    credentials=frozenset({"CHIME_TOKEN", "CHIME_WEBHOOK_SECRET"}),
    webhook_credential="CHIME_WEBHOOK_SECRET",
)


@postgres
@pytest.mark.parametrize("sandbox", [False, True], ids=["host", "sandbox"])
async def test_a_trackers_credential_never_reaches_a_run(
    maker: async_sessionmaker[AsyncSession], master_key: None, sandbox: bool
) -> None:
    """The manifest declares them and the store holds them. Factorial acts for the run on the
    tracker (design.md §7.1 item 9), so the run, its sandbox delivery and the events never see
    one: not its token, and not the secret its webhook verifies with, which a run could sign a
    delivery with."""
    world, adapter = await _delivering_world(maker, sandbox=sandbox, manifest=CHIME_MANIFEST)
    world.use_tracker(withheld_secrets=CHIME_HOOKED.credentials)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "CHIME_TOKEN", "tracker-secret")
        await store.put(session, world.project_id, "CHIME_WEBHOOK_SECRET", "tracker-hook-secret")

    with registered(CHIME_HOOKED):
        await run_tick(world)

    (spec,) = adapter.spawns
    assert CHIME_HOOKED.credentials & {*spec.secrets, *spec.secret_env} == set()
    assert spec.secrets["DB_PASSWORD"].get_secret_value() == "db-value"
    details = json.dumps([e.details for e in await event_rows(world)], default=str)
    assert "tracker-secret" not in details and "tracker-hook-secret" not in details


@postgres
async def test_a_credential_another_tracker_left_behind_never_reaches_a_run(
    maker: async_sessionmaker[AsyncSession], master_key: None
) -> None:
    """The project's tracker is GitHub now, but the row an earlier chime source stored is still
    a chime credential: a run never gets any registered tracker's."""
    chime = TrackerEntry(
        kind="chime",
        name="Chime",
        keys=NUMERIC_KEYS,
        code_host=False,
        connection="chime",
        build=lambda _connection: cast("Any", None),
        failure=lambda _exc: None,
        credentials=frozenset({"CHIME_TOKEN"}),
    )
    world, adapter = await _delivering_world(maker, sandbox=False, manifest=CHIME_MANIFEST)
    async with world.sessions() as session:
        await store.put(session, world.project_id, "CHIME_TOKEN", "tracker-secret")

    with registered(chime):
        await run_tick(world)

    (spec,) = adapter.spawns
    assert "CHIME_TOKEN" not in spec.secrets
    assert spec.secrets["DB_PASSWORD"].get_secret_value() == "db-value"


@postgres
async def test_a_gitlab_run_gets_neither_stored_gitlab_secret(
    maker: async_sessionmaker[AsyncSession],
    master_key: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nothing(*_: object, **__: object) -> dict[str, SecretStr]:
        return {}

    world, _ = await _delivering_world(maker, sandbox=False)
    monkeypatch.setattr(GitLabForge, "grant_run_secrets", nothing)
    forge = GitLabForge(cast("Any", None))
    tracker = GitLabTracker(cast("Any", None))
    async with world.sessions() as session:
        await store.put(session, world.project_id, "GITLAB_WEBHOOK_SECRET", "hook")
        host = ProjectBindings(
            Bindings(tracker, forge), code_repo="acme/app", tracker_ref="acme/app"
        )
        tick = SimpleNamespace(
            session=session,
            ticket=SimpleNamespace(project_id=world.project_id, external_key="12"),
            host=lambda: host,
            now=world.clock.now,
        )
        given = await run_secrets(
            cast("Any", tick),
            replace(RESOLVED_AGENT, manifest=GITLAB_MANIFEST),
            "acme/app",
            run_id=1,
        )
    assert set(given.values) == {"DB_PASSWORD", *TICKET_ENV}


# ----------------------------------------------------------------- interactive sessions


@postgres
@pytest.mark.parametrize("terminal_enabled", [False, True], ids=["switch-off", "switch-on"])
async def test_every_spawn_is_a_session_whatever_the_terminal_switch(
    maker: async_sessionmaker[AsyncSession], terminal_enabled: bool
) -> None:
    """The terminal switch cannot start a headless run: it gates only a browser's attach, typing
    and reopen."""
    slug = _runtime_slug()
    adapter = FakeAdapter()
    world = await _build_world(
        maker,
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={slug: ("claude_api", adapter)},
        sessions=SessionPolicy(terminal_enabled=terminal_enabled),
    )

    await run_tick(world)

    assert "terminal" in await _spawned(world)


@postgres
async def test_a_spawn_says_when_its_token_was_minted(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """An adapter never mints, so a rollover reads the token's age from here."""
    world, adapter = await interactive_world(maker)

    await run_tick(world)

    spawned = await _spawned(world)
    assert spawned["minted_at"] == world.clock.now.isoformat()
    assert spawned["cli_pin"] == adapter.pinned_version


#: A full sentence, as the adapters now word their refusals: the comment ends it only once.
_DRIFT = "claude reported 2.1.290; the pin is 2.1.284: install the pin on the worker's host."


async def _refused(maker: async_sessionmaker[AsyncSession]) -> tuple[World, FakeAdapter]:
    world, adapter = await interactive_world(maker)
    adapter.refusal = _DRIFT
    await run_tick(world)
    return world, adapter


def _comments(world: World) -> list[str]:
    return [body for kind, body in world.projector.calls if kind == "comment"]


async def _refusals(world: World) -> list[dict[str, Any]]:
    return [dict(e.details) for e in await event_rows(world) if e.type == EventType.SPAWN_REFUSED]


@postgres
async def test_a_refused_spawn_blocks_with_its_fix_and_spends_no_attempt(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """CLI drift after an image rebuild refuses every spawn on the host: a refusal that spent an
    attempt would escalate every ticket for good over a fix the operator makes once."""
    world, _ = await _refused(maker)

    assert await step_runs(world) == []
    assert world.minted == []
    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    assert LABEL_BLOCKED in world.github.issue.labels
    (refused,) = await _refusals(world)
    assert refused == {"step": "plan", "runtime": refused["runtime"], "refusal": _DRIFT}
    assert refused["runtime"].startswith("rt-")
    (comment,) = _comments(world)
    assert f"{_DRIFT.removesuffix('.')}. Factorial checks again" in comment
    assert ".." not in comment
    assert "every 5 minutes" in comment
    assert EventType.ESCALATED not in await event_types(world)


_HOST = "this deployment runs agents in cloud sandboxes only"


@postgres
async def test_a_host_runtime_spawns_nothing_while_the_deployment_holds_its_app_key(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """The offers gate creating a runtime only: one made before still names the host, whatever
    connection its project uses."""
    world, adapter = await interactive_world(maker)
    world.deps = replace(world.deps, host_refusal=HOST_REFUSED)
    for _ in range(3):
        await run_tick(world)
        world.clock.advance(world.deps.sessions.parked_recheck)
    remove_label(world, LABEL_BLOCKED)
    for _ in range(3):
        await run_tick(world)

    assert adapter.spawns == [] and world.minted == []
    assert await step_runs(world) == []
    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    # One for the block, one for the person's release of it: held, not repeated per tick.
    comments = [body for body in _comments(world) if "can't start" in body]
    assert len(comments) == 2 and all(_HOST in body for body in comments)

    world.deps = replace(world.deps, host_refusal=None)
    world.clock.advance(world.deps.sessions.parked_recheck)
    await run_tick(world)
    await run_tick(world)
    assert len(adapter.spawns) == 1


@postgres
async def test_the_spawn_itself_refuses_a_host_the_first_ask_let_through(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none(*_: object) -> None:
        return None

    world, adapter = await interactive_world(maker)
    world.deps = replace(world.deps, host_refusal=HOST_REFUSED)
    monkeypatch.setattr(agent_steps_module, "_spawn_refusal", none)
    await run_tick(world)
    await run_tick(world)

    assert adapter.spawns == [] and world.minted == []
    assert EventType.ESCALATED in await event_types(world)
    (run,) = await step_runs(world)
    assert run.failure_reason is not None and _HOST in run.failure_reason


@postgres
async def test_a_sandbox_runtime_still_spawns_while_the_host_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    slug = _runtime_slug()
    adapter = _Sandboxed()
    world = await _build_world(
        maker,
        resolved_agent=CODEX_AGENT,
        config=_process_on_runtime(f"proc-{slug}", slug),
        runtimes={slug: ("codex_api", adapter)},
    )
    await _on_e2b(world, slug, permit=True)
    world.deps = replace(world.deps, host_refusal=HOST_REFUSED)
    await run_tick(world)
    assert len(adapter.spawns) == 1


def test_the_worker_refuses_the_host_exactly_when_the_app_is_configured() -> None:
    app = GitHubAppSettings(
        app_id="1",
        slug="s",
        private_key=SecretStr("-----BEGIN PRIVATE KEY-----"),
        webhook_secret=SecretStr("w"),
        client_id="c",
        client_secret=SecretStr("s"),
    )
    on = make_settings().model_copy(update={"github_app": app})
    assert production_deps(on).host_refusal == HOST_REFUSED
    assert production_deps(make_settings()).host_refusal is None


async def test_the_worker_says_at_boot_that_the_host_is_refused(
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _log_spawn_refusals([], HOST_REFUSED)
    assert HOST_REFUSED in caplog.text
    caplog.clear()
    await _log_spawn_refusals([], None)
    assert caplog.text == ""


@postgres
async def test_a_refused_spawn_is_asked_again_only_every_parked_recheck(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A parked ticket ticks every 30 seconds, and on E2B each ask is a read of the vendor's
    API with the runtime's key."""
    world, adapter = await _refused(maker)
    assert adapter.refusal_asks == 1

    await run_tick(world)
    assert adapter.refusal_asks == 1
    world.clock.advance(world.deps.sessions.parked_recheck - timedelta(seconds=1))
    await run_tick(world)
    assert adapter.refusal_asks == 1
    world.clock.advance(timedelta(seconds=1))
    await run_tick(world)
    assert adapter.refusal_asks == 2

    assert await step_runs(world) == []
    assert len(_comments(world)) == 1
    assert len(await _refusals(world)) == 1
    assert (await ticket_row(world)).status == TicketStatus.BLOCKED


@postgres
async def test_a_cleared_refusal_continues_the_ticket_by_itself_on_attempt_one(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """The memo of the last ask is process memory, so a worker restart reads the log: a ticket
    whose block is a refused spawn is asked again at once."""
    world, adapter = await _refused(maker)
    adapter.refusal = None
    world.deps.spawn_rechecks.clear()

    await run_tick(world)
    assert (await ticket_row(world)).status == TicketStatus.RUNNING
    assert _comments(world)[-1] == "The runtime can run a session now: starting `plan` (attempt 1)."
    await run_tick(world)

    assert len(adapter.spawns) == 1
    (run,) = await step_runs(world)
    assert run.attempt == 1


@postgres
async def test_a_refusal_whose_runtime_is_gone_stays_blocked_until_a_person_releases_it(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Nothing was asked, so nothing says the runtime can run a session: the release is a
    person's, and the attempt it grants fails permanently saying why."""
    world, adapter = await _refused(maker)
    slug = (await _refusals(world))[0]["runtime"]
    async with world.sessions() as session:
        row = (await session.execute(select(Runtime).where(Runtime.slug == slug))).scalar_one()
        await session.delete(row)
        await session.commit()

    world.clock.advance(world.deps.sessions.parked_recheck)
    await run_tick(world)

    assert (await ticket_row(world)).status == TicketStatus.BLOCKED
    assert len(_comments(world)) == 1
    assert EventType.UNBLOCKED not in await event_types(world)

    remove_label(world, LABEL_BLOCKED)
    await run_tick(world)
    await run_tick(world)
    await _assert_refused_permanently(world, adapter, slug, "which doesn't exist")


@postgres
async def test_unblocking_a_refused_spawn_asks_again_at_once(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world, adapter = await _refused(maker)
    adapter.refusal = None

    remove_label(world, LABEL_BLOCKED)
    await run_tick(world)
    await run_tick(world)

    assert len(adapter.spawns) == 1


@postgres
async def test_an_e2b_outage_while_checking_the_verdict_is_retried_not_escalated(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world, adapter = await interactive_world(maker)
    adapter.refusal_error = AdapterUnavailable("E2B did not answer")

    with pytest.raises(AdapterUnavailable):
        await run_tick(world)

    assert await step_runs(world) == []
    assert world.minted == []
    assert (await ticket_row(world)).status != TicketStatus.BLOCKED

    adapter.refusal_error = None
    await run_tick(world)

    assert len(adapter.spawns) == 1
