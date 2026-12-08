"""The RunSpec an agent step spawns with: where it runs (`_place`), the forge it reaches, its
MCP servers, and `_build_run_spec`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.registry import tracker_kind_for
from orchestrator.config import (
    AgentStep,
    expand,
    expand_prompt,
)
from orchestrator.db.models import (
    Project,
    Runtime,
)
from orchestrator.factorial import ResolvedAgent
from orchestrator.factorial.runtime_policy import (
    SettingsInvalid,
    egress_allowlist,
    runtime_permitted,
)
from orchestrator.factorial.runtimes import (
    ISOLATION_PLACES,
    RuntimeDetailsInvalid,
    bedrock_model_of,
    declared_kind_for,
    isolation_of,
    requires_stored_credential,
)
from orchestrator.factorial.sandbox_team import SandboxTeam, managed_gap
from orchestrator.forge.host import GITHUB_ORIGIN, ForgeHost, forge_host
from orchestrator.worker.inputs import (
    ResolvedInputs,
    _resolve_inputs,
    run_secrets,
    sandbox_delivery,
)
from orchestrator.worker.rework import (
    ConflictFix,
    conflict_fix_instructions,
)
from orchestrator.worker.runtime_adapters import RuntimeRefused, workspace_key
from orchestrator.worker.templates import _expected_artifacts
from orchestrator.worker.tick_context import (
    _Tick,
)
from orchestrator.worker.ticket_access import run_prompt_values
from runtime.contract import (
    AgentPrompts,
    AgentRuntimeError,
    AgentSkill,
    ForgeTarget,
    McpServerSpec,
    McpTransport,
    PreviewHost,
    RunInput,
    RunSpec,
    RuntimeAdapter,
    ShownFile,
    SkillScope,
)
from runtime.contract import Workspace as RunWorkspace


async def _runtime_row(tick: _Tick) -> Runtime:
    """The registry row the pinned snapshot's `runtime: <slug>` names.

    Refused permanently (`RuntimeRefused` is a `RuntimeError`) when it names none, which sync
    refuses now, or a slug with no row: the snapshot is pinned, so a retry would read the same
    slug against the same registry, and only an operator creating the runtime — or
    re-registering the process — changes the answer.
    """
    slug = tick.config.runtime
    if slug is None:
        raise RuntimeRefused(
            "process names no runtime: add `runtime: <slug>` with a Runtime from the Runtimes "
            "page and sync, then restart the ticket"
        )
    if tick.deps.load_runtime is None or tick.deps.runtime_adapters is None:
        raise RuntimeError(
            f"process names runtime {slug!r} but this worker has no runtime registry wired "
            "(see orchestrator.worker.context.production_deps)"
        )
    row = await tick.deps.load_runtime(tick.session, tick.project.organization_id, slug)
    if row is None:
        raise RuntimeRefused(
            f"the process names the runtime {slug}, which doesn't exist: create it on the "
            "Runtimes page, or point the process at one that exists"
        )
    return row


@dataclass(frozen=True, slots=True)
class _Placement:
    """The runtime row a spawn goes on and its adapter, resolved once before the attempt's row
    exists. A refusal is kept for `_build_run_spec` to raise where it always did, after the
    agent resolves, so an attempt still fails on the first error in that order."""

    runtime: Runtime
    isolation: str | None = None
    adapter: RuntimeAdapter | None = None
    #: The E2B team the adapter was pointed at; None on the host.
    team: SandboxTeam | None = None
    #: The row's details or the project's permit list did not read: raised before the egress
    #: list is.
    unreadable: SettingsInvalid | RuntimeDetailsInvalid | None = None
    #: Not permitted, no adapter for the row, or its key did not read: raised after it.
    refused: Exception | None = None


async def _place(tick: _Tick) -> _Placement:
    """Raises what `_runtime_row` does, and an `AgentRuntimeError`, which the tick retries."""
    runtime = await _runtime_row(tick)
    try:
        isolation = isolation_of(runtime.details)
        permitted = runtime_permitted(tick.project.settings, runtime.slug, isolation)
    except (SettingsInvalid, RuntimeDetailsInvalid) as exc:
        return _Placement(runtime, unreadable=exc)
    if not permitted:
        # The repo selects, the operator permits (decision 25): a commit to `.factorial/`
        # cannot move a project's code onto a substrate its operator did not name.
        refused = RuntimeRefused(
            f"the runtime {runtime.slug} runs {ISOLATION_PLACES[isolation]}, which this project "
            "doesn't permit: permit it under Permits in the project's Runtime settings"
        )
        return _Placement(runtime, isolation, refused=refused)
    assert tick.deps.runtime_adapters is not None  # `_runtime_row` checked
    try:
        team = await workspace_key(tick.session, runtime, tick.deps.managed_sandbox)
        adapter = tick.deps.runtime_adapters.for_runtime(runtime, team=team, repoint=True)
    except AgentRuntimeError:
        raise
    except (RuntimeError, RuntimeDetailsInvalid, SettingsInvalid) as exc:
        # A key that does not decrypt included: its attempt fails permanently, saying why.
        return _Placement(runtime, isolation, refused=exc)
    # Refused here rather than by the adapter's spawn, whose sentence would send a person to
    # store a key or choose a template the managed team does not let them.
    if team is not None and (gap := managed_gap(team, runtime.slug)) is not None:
        return _Placement(runtime, isolation, team=team, refused=RuntimeRefused(gap))
    return _Placement(runtime, isolation, adapter, team)


async def _placement(tick: _Tick) -> _Placement | None:
    """`_place`, or None when there is no row to place on yet."""
    if tick.deps.load_runtime is None or tick.deps.runtime_adapters is None:
        return None
    try:
        return await _place(tick)
    except RuntimeRefused:
        return None


async def _build_run_spec(
    tick: _Tick,
    step: AgentStep,
    attempt: int,
    placement: _Placement,
    run_id: int,
    *,
    entered_by: str | None,
    extra_inputs: tuple[RunInput, ...] = (),
    fix: ConflictFix | None = None,
) -> RunSpec:
    """Everything the substrate needs — and nothing about labels, promotion or merging.

    A conflict `fix` keeps the step's agent and replaces only its workspace branches, its
    instructions and its inputs: an input is data under the agent's own instructions, which
    describe a build, so it cannot carry the job.

    The mapping from `ResolvedAgent` (repo config, read at a pinned sha) onto the runtime
    contract's `AgentPrompts` / `AgentSkill` lives here on purpose: `orchestrator.factorial`
    must not
    import `runtime.contract`, and the runtime must not know how config is resolved. This
    function is the one seam that knows both (CLAUDE.md, division of labor).
    """
    if tick.deps.resolve_agent is None:
        raise RuntimeError(
            "no agent source is configured; the worker cannot build a RunSpec "
            "(see orchestrator.worker.context.production_deps)"
        )
    repo = expand(step.workspace.repo, tick.values)
    resolved = await tick.deps.resolve_agent(
        tick.session, tick.project, step.agent, tick.agent_pins, tick.config_repo
    )
    manifest = resolved.manifest

    # Refused before the secrets resolution and token mint below: anything refusable without a
    # side effect is refused first, so a capability mismatch never mints a live token to throw
    # away.
    mcp_servers = _mcp_servers(resolved)
    runtime = placement.runtime
    if placement.unreadable is not None:
        raise RuntimeRefused(str(placement.unreadable)) from placement.unreadable
    egress: tuple[str, ...] = ()
    try:
        # Only a sandbox filters egress, so a host run is never refused over this list.
        if placement.isolation != "local_cli":
            egress = egress_allowlist(tick.project.settings)
    except (SettingsInvalid, RuntimeDetailsInvalid) as exc:
        raise RuntimeRefused(str(exc)) from exc
    if placement.refused is not None:
        raise placement.refused
    adapter = placement.adapter
    assert adapter is not None
    # Asked again where the spawn is decided: `_spawn_refusal` passes a placement it never saw.
    if placement.isolation == "local_cli" and tick.deps.host_refusal is not None:
        raise RuntimeRefused(tick.deps.host_refusal)
    if mcp_servers and not adapter.supports_mcp:
        # Reachable on any adapter whose `supports_mcp` is False, so a manifest declaring
        # `mcp:` servers that runs there hits this.
        # Without the check the manifest clears the operator allowlist and then dies inside
        # `adapter.spawn()` as a bare `SpawnError`, classified INFRASTRUCTURE — an invisible
        # attempt-1-forever spin the ticket never surfaces, since it never reaches BLOCKED.
        #
        # This reads `supports_mcp`, a capability the contract already asks every adapter to
        # publish; it does not re-implement the adapter's own `_reject_mcp` enforcement, which
        # still fires for any other caller of `spawn()`.
        #
        # No mirror check for `supports_blind_workspace`: the orchestrator cannot construct
        # `isolation="blind"` today, so it would be an untestable dead branch. It belongs with the
        # Complex lane's blind-builder re-entry.
        names = ", ".join(server.name for server in mcp_servers)
        raise RuntimeError(
            f"agent {step.agent!r} declares MCP server(s) ({names}), but this project's runtime "
            "can't connect MCP servers. Remove the mcp block from the agent's manifest, or run "
            "this project on a runtime that supports MCP"
        )

    preview = step.preview
    # Public only where the substrate can serve a preview: a host adapter refuses the request,
    # and a producer-published preview needs no workspace (decision 54).
    public = (
        preview is not None
        and preview.enabled
        and preview.served_by_runtime
        and isinstance(adapter, PreviewHost)
    )
    public_ports = tuple(service.port for service in preview.services) if public and preview else ()

    # Before the mint, for the same reason as the capability checks above: a run whose images
    # this adapter cannot take is refused before a token exists to throw away.
    resolved_inputs = (
        await _resolve_inputs(tick, step, attempt, entered_by)
        if fix is None
        else ResolvedInputs(inputs=())
    )
    if resolved_inputs.attachments and not adapter.supports_attachments:
        raise RuntimeError(
            f"the inputs of step {step.name!r} include {len(resolved_inputs.attachments)} "
            "image(s), but this project's runtime can't pass images to the agent. Run this "
            "project on a runtime that can"
        )

    # Before the mint, as every refusal above: a fix's instructions refuse an unsafe branch name.
    # A fix's are the orchestrator's own and name the ticket by no placeholder.
    instructions = (
        expand_prompt(
            resolved.instructions, run_prompt_values(tick.host(), tick.ticket.external_key)
        )
        if fix is None
        else conflict_fix_instructions(fix)
    )
    run_secret_set = await run_secrets(
        tick,
        resolved,
        repo,
        runtime_id=runtime.id,
        run_id=run_id,
    )
    secrets = run_secret_set.values
    # Only a sandbox keeps secrets out of the agent's environment, so only it needs telling.
    secret_routes, secret_env = (
        await sandbox_delivery(tick, resolved, runtime.type, run_secret_set)
        if placement.isolation != "local_cli"
        else ((), ())
    )

    return RunSpec(
        agent=step.agent,
        ticket=tick.ticket.external_key,
        organization=tick.project.organization_slug,
        workspace=RunWorkspace(
            repo=repo,
            # A fix starts its checkout at the pull request's head, on the concrete name the
            # send-back read.
            base=expand(step.workspace.base, tick.values) if fix is None else fix.head_ref,
            # `{slug}` survives expansion on purpose: the agent chooses it (design.md §6).
            branch=expand(step.workspace.branch, tick.values) if fix is None else fix.head_ref,
            config_sha=tick.config_sha,
        ),
        # Contents, not paths, and read at `resolved.commit_sha` — what runs is exactly what the
        # registry pinned, not whatever the substrate would have checked out.
        prompts=AgentPrompts(
            system=resolved.system_prompt,
            instructions=instructions,
        ),
        skills=tuple(
            AgentSkill(
                name=skill.name,
                content=skill.content,
                scope=SkillScope(skill.scope),
                references=dict(skill.references),
            )
            for skill in resolved.skills
        ),
        mcp=mcp_servers,
        forge=await _run_forge(tick.session, tick.project),
        # A fix delivers to an existing pull request, not what the step's postconditions name.
        expected_artifacts=_expected_artifacts(step, tick.values) if fix is None else (),
        inputs=(*resolved_inputs.inputs, *extra_inputs),
        attachments=resolved_inputs.attachments,
        missing_attachments=resolved_inputs.missing,
        secrets=secrets,
        secret_routes=secret_routes,
        secret_env=secret_env,
        model=(
            bedrock_model_of(runtime.details)
            if not requires_stored_credential(runtime.type)
            else manifest.model
        ),
        max_turns=manifest.limits.max_turns,
        # The family alone: the row's type says it, whatever the manifest still declares.
        runtime_options={"kind": declared_kind_for(runtime.type)},
        egress=egress,
        public=public,
        public_ports=public_ports,
        shown_files=_shown_files(step, tick.values),
    )


async def _run_forge(session: AsyncSession, project: Project) -> ForgeTarget:
    return forge_target(forge_host(project, await tracker_kind_for(session, project)))


def forge_target(host: ForgeHost) -> ForgeTarget:
    if host.web_origin == GITHUB_ORIGIN:
        return ForgeTarget(ca_pem=host.ca_pem or "")
    return ForgeTarget(
        kind=host.kind, git_host=host.git_host, api_url=host.api_url, ca_pem=host.ca_pem or ""
    )


def _shown_files(step: AgentStep, values: Mapping[str, str]) -> tuple[ShownFile, ...]:
    """`preview.files` as the run is told them, expanded exactly as `workspace.branch` is:
    `{slug}` stays for the agent to choose until it resolves."""
    preview = step.preview
    if preview is None or not preview.enabled:
        return ()
    return tuple(
        ShownFile(path=expand(declared.path, values), label=declared.display_label)
        for declared in preview.files
    )


def _mcp_servers(resolved: ResolvedAgent) -> tuple[McpServerSpec, ...]:
    """`.factorial/mcp/*.yaml`, as resolved and allowlisted, onto the runtime contract.

    Header and env values travel with their `{secrets.KEY}` references intact — rendering them
    here would put credentials in a `RunSpec`, which reaches logs, events and error payloads
    (design.md §7.5). The adapter renders them at injection time and nowhere else.
    """
    servers: list[McpServerSpec] = []
    for server in resolved.mcp_servers:
        http, stdio = server.manifest.http, server.manifest.stdio
        servers.append(
            McpServerSpec(
                name=server.name,
                transport=McpTransport(server.manifest.transport),
                url=http.url if http is not None else None,
                command=stdio.command if stdio is not None else None,
                args=stdio.args if stdio is not None else (),
                headers=dict(http.headers) if http is not None else {},
                env=dict(stdio.env) if stdio is not None else {},
                tools_allow=server.manifest.tools.allow,
                required=server.manifest.required,
            )
        )
    return tuple(servers)
