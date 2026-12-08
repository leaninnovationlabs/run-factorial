"""Project reads shared by the dashboard routes and the MCP tools.

Moved out of `api/routes/admin.py` because a tool calls them; what only a route needs stays there.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.registry import (
    display_of,
    every_tracker_credential,
    project_people,
    registered_trackers,
    shown_tracker,
    tracker_kind_of,
)
from orchestrator.api.readiness import (
    blockers,
    core_items,
    default_or_note,
    github_standing,
    named_runtimes,
    parse_snapshots,
    probe_keys,
    process_summaries,
    runtime_items,
    secret_gap,
    tracker_users_item,
    tracker_webhook_item,
    tracker_webhook_url,
)
from orchestrator.api.schemas.admin import (
    AlwaysEgressOut,
    ForgeDisplayOut,
    ProjectDetail,
    SecretDeliveryOut,
    TicketSourceOut,
    TrackerDisplayOut,
)
from orchestrator.api.schemas.dashboard import ProjectsUsageOut, ProjectUsageOut
from orchestrator.api.services.egress_hosts import default_hosts, egress_menu, known_egress_hosts
from orchestrator.api.services.refs import ticket_source
from orchestrator.db.models import (
    Organization,
    ProcessVersion,
    Project,
    Runtime,
    Ticket,
    TicketSource,
    TicketStatus,
    intake_repo,
)
from orchestrator.events import analytics
from orchestrator.events.read_models import blocked_clause
from orchestrator.factorial import RepoConfigSource
from orchestrator.factorial.mcp_policy import McpAllowlistInvalid, parse_allowlist
from orchestrator.factorial.registry import adopters, latest_process_versions, offered_version
from orchestrator.factorial.runtime_policy import EGRESS_NOTES_KEY
from orchestrator.factorial.runtimes import RuntimeDetailsInvalid, row_registry_kind
from orchestrator.forge.host import forge_host
from orchestrator.github.connection import CONNECTION_SECRETS
from orchestrator.plans import Plans
from orchestrator.secrets import store
from orchestrator.settings import ManagedSandbox
from orchestrator.worker.run_spec import forge_target
from runtime.adapters._cli.forge import forge_env, run_forge
from runtime.adapters.e2b import ClaudeE2bAdapter, CodexE2bAdapter
from runtime.adapters.e2b.adapter import always_egress


@dataclass(frozen=True, slots=True)
class ProjectSummary:
    """One project as both lists draw it. The dashboard's list reads `project`; the MCP tool
    reads the lanes and the counts."""

    project: Project
    default_process: str | None
    #: Available lanes in key order; retired ones are absent (`latest_process_versions`).
    lanes: tuple[str, ...]
    open_tickets: int
    #: Counted with `blocked_clause`, so it matches `select_tickets(state="blocked")`.
    blocked_tickets: int


def tracker_out(project: Project, source: TicketSource | None) -> TrackerDisplayOut | None:
    """How the page names and links the project's tickets; None for a tracker this deployment
    does not install."""
    shown = shown_tracker(
        str(source.kind) if source is not None else None,
        intake_repo(project, source),
        project.settings,
    )
    return None if shown is None else TrackerDisplayOut.model_validate(shown.payload())


async def list_projects(session: AsyncSession, organization_id: int) -> list[ProjectSummary]:
    """The organization's projects in id order, in three statements however many projects there
    are."""
    projects = (
        (
            await session.execute(
                select(Project)
                .where(Project.organization_id == organization_id)
                .order_by(Project.id)
            )
        )
        .scalars()
        .all()
    )
    lanes: dict[int, list[str]] = {}
    lane_rows = await session.execute(
        select(ProcessVersion.project_id, ProcessVersion.process_key)
        .join(Project, Project.id == ProcessVersion.project_id)
        .where(offered_version())
        .distinct()
        .order_by(ProcessVersion.project_id, ProcessVersion.process_key)
    )
    for project_id, process_key in lane_rows.all():
        lanes.setdefault(project_id, []).append(process_key)
    count_rows = await session.execute(
        select(
            Ticket.project_id,
            func.count(Ticket.id).filter(Ticket.closed_at.is_(None)),
            func.count(Ticket.id).filter(blocked_clause()),
        ).group_by(Ticket.project_id)
    )
    counts = {int(r[0]): (int(r[1]), int(r[2])) for r in count_rows.all()}

    summaries: list[ProjectSummary] = []
    for project in projects:
        default, _ = default_or_note(project)
        open_tickets, blocked_tickets = counts.get(project.id, (0, 0))
        summaries.append(
            ProjectSummary(
                project=project,
                default_process=default,
                lanes=tuple(lanes.get(project.id, [])),
                open_tickets=open_tickets,
                blocked_tickets=blocked_tickets,
            )
        )
    return summaries


async def projects_usage(session: AsyncSession, organization_id: int) -> ProjectsUsageOut:
    """Every project's sums as of one clock read (`events.analytics.projects_usage`)."""
    as_of = datetime.now(UTC)
    rows = await analytics.projects_usage(session, organization_id, as_of=as_of)
    return ProjectsUsageOut(
        as_of=as_of, projects=[ProjectUsageOut.model_validate(row) for row in rows]
    )


_SANDBOX_HARNESSES: Final = {
    adapter.kind: adapter.harness for adapter in (ClaudeE2bAdapter, CodexE2bAdapter)
}


def always_egress_rows(
    project: Project,
    tracker_kind: str,
    runtimes: Iterable[Runtime],
) -> list[AlwaysEgressOut]:
    """What a sandbox run of `project` reaches beyond its egress list, as `E2bAdapter._allow`
    builds it: none when no lane's runtime is a sandbox, or when its forge's CA refuses the
    spawn."""
    found = []
    for runtime in runtimes:
        try:
            found.append(_SANDBOX_HARNESSES.get(row_registry_kind(runtime.type, runtime.details)))
        except RuntimeDetailsInvalid:
            continue
    harnesses = [harness for harness in dict.fromkeys(found) if harness is not None]
    if not harnesses:
        return []
    target = forge_target(forge_host(project, tracker_kind))
    if target.ca_pem:
        return []
    forge = run_forge(forge_env(target))
    rows = [
        AlwaysEgressOut(host=host, purpose=purpose)
        for harness in harnesses
        for host, purpose in always_egress(harness, forge)
    ]
    try:
        allowlist = parse_allowlist(project.settings)
    except McpAllowlistInvalid:
        allowlist = ()
    for entry in allowlist:
        host = urlsplit(entry.url or "").hostname
        if host:
            rows.append(
                AlwaysEgressOut(
                    host=host,
                    purpose=f"MCP server {entry.name}, when an agent uses it",
                    when_used=True,
                )
            )
    unique: dict[str, AlwaysEgressOut] = {}
    for row in rows:
        unique.setdefault(row.host, row)
    return list(unique.values())


async def project_detail(
    session: AsyncSession,
    project: Project,
    *,
    config_source: RepoConfigSource | None,
    managed: ManagedSandbox,
    plans: Plans,
    allowed_egress: Sequence[str],
    webhook_reachable: bool = True,
    public_base: str = "",
) -> ProjectDetail:
    """One project with everything that needs no live GitHub state.

    `secret_gap` still reads the pinned agent manifests, which is a GitHub read. It is memoized
    on the immutable sha it reads at, so it costs round trips once per synced commit and nothing
    afterwards. Its failures degrade to `warnings`, so an outage never bricks this read.
    """
    source = await ticket_source(session, project.id)
    default, default_note = default_or_note(project)
    versions = list((await latest_process_versions(session, project.id)).values())
    configs, parse_notes = parse_snapshots(versions)
    runtimes = await named_runtimes(session, project.organization_id, configs)
    gap = await secret_gap(session, config_source, project, configs, runtimes)
    owner = await session.get(Organization, project.organization_id)
    assert owner is not None
    runtime_rows = await runtime_items(
        session,
        configs,
        runtimes,
        project.settings,
        managed=managed,
        managed_starts=plans.starts(owner, managed, now=datetime.now(UTC)),
    )
    github = await github_standing(session, project, source, webhook_reachable=webhook_reachable)
    tracker_kind = tracker_kind_of(project, source.kind if source else None)
    tracker = registered_trackers().get(tracker_kind)
    # A connection's secrets are shown where the connection is set, never as project secrets.
    hidden = CONNECTION_SECRETS | every_tracker_credential()
    users_row = tracker_users_item(await project_people(session, project), configs)
    hook_url = "" if tracker is None else tracker_webhook_url(public_base, project.id, tracker)
    hook_row = tracker_webhook_item(source, tracker, webhook_url=hook_url)
    # Beside the runtime rows: decided from the database alone, and never a blocker.
    rows = [*runtime_rows, *(row for row in (hook_row, users_row) if row is not None)]

    counts = (
        await session.execute(
            select(
                func.count(Ticket.id),
                func.count(Ticket.id).filter(Ticket.closed_at.is_(None)),
                func.count(Ticket.id).filter(Ticket.status == TicketStatus.EXITED),
            ).where(Ticket.project_id == project.id)
        )
    ).one()
    known = await known_egress_hosts(session)

    return ProjectDetail(
        id=project.id,
        organization=project.organization_slug,
        name=project.name,
        github_repo=project.github_repo,
        description=project.description,
        settings=project.settings,
        active=project.active,
        created_at=project.created_at,
        forge=ForgeDisplayOut(
            **display_of(project, source.kind if source else None).payload()
        ),
        tracker=tracker_out(project, source),
        ticket_source=TicketSourceOut.model_validate(source) if source else None,
        processes=process_summaries(
            versions, default=default, adopted=await adopters(session, project.id)
        ),
        default_process=default,
        ticket_count=int(counts[0]),
        open_ticket_count=int(counts[1]),
        exited_ticket_count=int(counts[2]),
        secret_names=[n for n in await store.list_names(session, project.id) if n not in hidden],
        declared_secrets=gap.declared,
        runtime_provided_secrets=gap.runtime_provided,
        secret_deliveries=[
            SecretDeliveryOut(name=name, mode=d.mode, host=d.host, header=d.header)
            for name, d in (await store.deliveries(session, project.id)).items()
            if name not in hidden
        ],
        allowed_egress=list(allowed_egress),
        default_egress=default_hosts(known),
        egress_purposes={row.host: row.purpose for row in known},
        egress_notes=_egress_notes(project.settings),
        egress_menu=egress_menu(known),
        always_egress=always_egress_rows(project, tracker_kind, runtimes.values()),
        blockers=blockers(source, versions, gap.missing, default, github),
        warnings=parse_notes
        + gap.notes
        + ([default_note] if default_note else [])
        + [r.detail for r in rows if r.detail],
        readiness=[
            *core_items(source, versions, gap.missing, default, github),
            *rows,
        ],
        probe_keys=probe_keys(configs, tracker_elsewhere=tracker is None or not tracker.code_host),
    )


def _egress_notes(settings: dict[str, object]) -> dict[str, str]:
    notes = settings.get(EGRESS_NOTES_KEY)
    if not isinstance(notes, dict):
        return {}
    return {
        h.strip().lower(): n
        for h, n in notes.items()
        if isinstance(h, str) and isinstance(n, str)
    }
