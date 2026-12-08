"""Admin surface: projects and their readiness, ticket source, secrets, labels, process versions
and pending issues, plus the config-PR builder. The derivations behind readiness live in
`api/readiness.py`.

Nothing here touches the state machine — admitting a ticket, promoting a step, spawning an agent
and merging a PR are the worker's (CLAUDE.md, division of labor). `PUT /projects/{id}/active` only
flips a column the worker reads when choosing what to admit from; tickets in flight keep running.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Annotated, Any, Final
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.access import Permission
from orchestrator.adapters.connection import ConnectionRefused
from orchestrator.adapters.people import TRACKER_USERS_KEY, checked_tracker_users
from orchestrator.adapters.registry import (
    TrackerEntry,
    credential_tracker,
    display_for_settings,
    display_of,
    every_tracker_credential,
    forge_kind_for,
    host_failure,
    is_code_host,
    people_of,
    project_forge,
    registered_trackers,
    tracker_credentials,
    tracker_kind_for,
    tracker_kind_of,
)
from orchestrator.api.access import SIGNED_IN, GrantDep, needs, require_dashboard_origin
from orchestrator.api.auth import PersonDep, PrincipalDep
from orchestrator.api.deps import (
    AccessReaderDep,
    ConfigBranchReaderDep,
    ConfigBranchSeederDep,
    ConfigCommitWriter,
    ConfigCommitWriterDep,
    ConfigSourceDep,
    ConfigSourceOptionalDep,
    ConnectionClientDep,
    GitHubForDep,
    LabelReaderDep,
    LabelWriterDep,
    OrganizationDep,
    ProtectionReaderDep,
    SessionDep,
    SettingsDep,
    TrackerDep,
    WorkflowsReaderDep,
    read_bindings,
)
from orchestrator.api.guards import NoEchoRoute, refuse_bad_name
from orchestrator.api.readiness import (
    TRACKER_TIMEOUT_SECONDS,
    access_item,
    all_label_palettes,
    behind_access,
    blockers,
    ci_workflows_item,
    config_branch_items,
    default_or_note,
    gate_approvers_item,
    github_standing,
    gitlab_access_item,
    host_of,
    label_item,
    named_runtimes,
    parse_snapshot,
    parse_snapshots,
    process_summaries,
    protection_item,
    secret_gap,
    shared_protection,
    tracker_item,
    tracker_label_item,
    tracker_unanswered,
    tracker_webhook_url,
)
from orchestrator.api.routes.github_app import DashboardPersonDep
from orchestrator.api.schemas.admin import (
    AgentDetailOut,
    ComparedCommitOut,
    ComparedFileOut,
    ComponentOut,
    ConfigAdoptionIn,
    ConfigAdoptionOut,
    ConfigBranchIn,
    ConfigBranchOut,
    ConfigCommitIn,
    ConfigCommitOut,
    ConfigFileContentOut,
    ConfigFileOut,
    ConfigFilesOut,
    ConfigIssueOut,
    ConfigPreviewIn,
    ConfigPreviewOut,
    ConfigRestoreIn,
    DefaultProcessIn,
    DefaultProcessMovedOut,
    DraftCheckOut,
    DraftProblemOut,
    FileProposalOut,
    ForgeDisplayOut,
    GitHubConnectionIn,
    GitHubConnectionOut,
    GitHubPermissionOut,
    LabelsCreated,
    LabelsListOut,
    LabelSpecOut,
    LocatedWarningOut,
    NotesChange,
    PendingIssueOut,
    PermitsChange,
    ProcessSummary,
    ProcessSyncOut,
    ProcessSyncResultOut,
    ProcessTemplateOut,
    ProcessTemplatesOut,
    ProcessValidateIn,
    ProcessValidateOut,
    ProcessVersionDetailOut,
    ProcessVersionOut,
    ProcessVersionRawOut,
    ProcessVersionSyncIn,
    ProjectActiveIn,
    ProjectDetail,
    ProjectIn,
    ProjectListItem,
    ProjectOut,
    ProjectPatch,
    ProjectPatched,
    ProjectReadiness,
    ReadinessItem,
    RestorePreviewOut,
    SecretDeliveryIn,
    SecretDeliveryOut,
    SecretList,
    SecretName,
    SecretValueIn,
    SettingFieldOut,
    TemplateLaneOut,
    TicketSourceIn,
    TicketSourceOut,
    TrackerConnectionIn,
    TrackerConnectionOut,
    TrackerOut,
    TrackerPersonOut,
    TrackerUserOut,
    TrackerUsersChange,
    TrackerUsersOut,
    UnknownHeadOut,
    VariantOfferOut,
    VocabularyOut,
    checked_repo,
)
from orchestrator.api.schemas.dashboard import ProjectsUsageOut
from orchestrator.api.services import adoption
from orchestrator.api.services import config as config_service
from orchestrator.api.services import github_connection as connection_service
from orchestrator.api.services import projects as project_service
from orchestrator.api.services.actor import Actor
from orchestrator.api.services.config import (
    ConfigCommitResult,
    ConfigDraft,
    ConfigProblem,
    NewFile,
    SyncedConfig,
)
from orchestrator.api.services.egress_hosts import default_hosts, known_egress_hosts
from orchestrator.api.services.errors import Conflict, as_sentence
from orchestrator.api.services.refs import ticket_source
from orchestrator.api.services.vocabulary import config_vocabulary
from orchestrator.config import ConfigError, ProcessConfig, parse_named_process, parse_process
from orchestrator.config.lint import LintWarning, lint_process
from orchestrator.config.loader import dump_config_yaml
from orchestrator.config.locate import Locator, locate_issues, parse_loc
from orchestrator.config.process_templates import CONFIG_SHELLS, PROCESS_TEMPLATES
from orchestrator.config.scaffold.assemble import FileDelete, FileEdit
from orchestrator.config.scaffold.propose import ComponentProposal, FileProposal
from orchestrator.db.models import (
    ProcessVersion,
    Project,
    Runtime,
    RuntimeCredential,
    Ticket,
    TicketSource,
    TicketSourceKind,
    TicketStatus,
    intake_repo,
)
from orchestrator.events import EventType, append
from orchestrator.factorial import CONFIG_BRANCH, DEFAULT_KEY
from orchestrator.factorial.inventory import config_inventory
from orchestrator.factorial.probe import AgentResolution, catalog_agents, resolve_agents
from orchestrator.factorial.registry import adopters, latest_process_versions
from orchestrator.factorial.runtime_policy import (
    EGRESS_KEY,
    EGRESS_NOTES_KEY,
    RUNTIME_KEY,
    SettingsInvalid,
    egress_allowlist,
    egress_covers,
    egress_hosts,
    validate_settings,
    without_stale_notes,
)
from orchestrator.factorial.runtimes import (
    credential_name_for,
    model_key_of,
    requires_stored_credential,
)
from orchestrator.forge.config_branch import ConfigBranchExists
from orchestrator.forge.contents import ContentsNotFound
from orchestrator.forge.host import GITHUB_ORIGIN, forge_host_for_settings, github_host
from orchestrator.forge.hosts import HostRefused, check_base_url, checked_github_host
from orchestrator.github.connection import CONNECTION_SECRETS, github_bag
from orchestrator.github.errors import AppNotInstalled
from orchestrator.github.scopes import APP_PERMISSIONS
from orchestrator.gitlab.client import GitLabError
from orchestrator.gitlab.project_client import SERVER_SECRETS, forget_moved_server, gitlab_bag
from orchestrator.plans import load_plans
from orchestrator.secrets import store
from orchestrator.settings import APP_PREFIX, Settings

log = logging.getLogger(__name__)

router = APIRouter(tags=["admin"])
#: Routes whose body carries a credential: a 422 here never echoes the input.
secret_router = APIRouter(tags=["admin"], route_class=NoEchoRoute)
#: Lists and creates within one organization, mounted at `/orgs/{org}` (`api.main`).
org_router = APIRouter(tags=["admin"])


async def _require_project(
    session: SessionDep, project_id: int, *, for_update: bool = False, key_share: bool = False
) -> Project:
    """`key_share` locks `FOR NO KEY UPDATE`: still exclusive among the project's editors, but
    an INSERT whose foreign key names the project, such as a webhook's event, does not wait."""
    query = select(Project).where(Project.id == project_id)
    if for_update or key_share:
        query = query.with_for_update(key_share=key_share)
    project = (await session.execute(query)).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    return project


async def _require_version(session: SessionDep, project_id: int, version_id: int) -> ProcessVersion:
    """One snapshot row by its own id, scoped to the project.

    Keyed on the row id rather than on `version`: two lanes may both be at version 1, so the
    number alone stopped identifying a row (design.md §4). `(process_key, version)` would work
    too, and would push a compound key into every client cache entry.
    """
    row = (
        await session.execute(
            select(ProcessVersion).where(
                ProcessVersion.project_id == project_id, ProcessVersion.id == version_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} has no process version {version_id}.",
        )
    return row


async def _latest_process_versions(session: SessionDep, project_id: int) -> list[ProcessVersion]:
    """`factorial.registry.latest_process_versions`, as the list every route here reads."""
    return list((await latest_process_versions(session, project_id)).values())


async def _require_configs(
    session: SessionDep, project_id: int
) -> tuple[Project, dict[str, ProcessConfig]]:
    project = await _require_project(session, project_id)
    configs, notes = parse_snapshots(await _latest_process_versions(session, project_id))
    if not configs:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=" ".join(notes) or "No process version yet. Sync .factorial/processes/ first.",
        )
    return project, configs


# ------------------------------------------------------------------------------ projects


async def _gitlab_host_resolves(settings: dict[str, Any]) -> None:
    """The GitLab host check with its DNS half, which the body's synchronous validator cannot
    run. The validator already refused a malformed `settings.gitlab`."""
    bag = settings.get("gitlab")
    base = bag.get("base_url") if isinstance(bag, dict) else None
    if not isinstance(base, str) or not base.strip():
        return
    try:
        await check_base_url(base)
    except HostRefused as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


async def _has_ready_runtime(session: SessionDep, organization_id: int) -> bool:
    """Whether one of the organization's runtimes holds the credential its type connects by:
    the rule the Runtimes list's Credential column draws (`credentialState` in the UI)."""
    rows = await session.execute(
        select(Runtime.type, Runtime.details, RuntimeCredential.name)
        .outerjoin(RuntimeCredential, RuntimeCredential.runtime_id == Runtime.id)
        .where(Runtime.organization_id == organization_id)
    )
    # A runtime on the Factorial Managed Key stores no model key by design.
    return any(
        not requires_stored_credential(rt)
        or model_key_of(details) == "managed"
        or name == credential_name_for(rt)
        for rt, details, name in rows
    )


@org_router.post("/projects", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
@needs(Permission.PROJECTS_MANAGE)
async def create_project(
    payload: ProjectIn, session: SessionDep, organization: OrganizationDep, config: SettingsDep
) -> ProjectOut:
    """Create a project. It starts inactive: the ticket source and process version have to land
    before the worker should read anything. A project's agents have nothing to run on until a
    runtime is connected, so onboarding asks for that first."""
    if not await _has_ready_runtime(session, organization.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Set up a runtime with a connected credential before you create a project.",
        )
    most = config.multi_org.max_projects_per_org
    if most is not None:
        # The row lock holds two creates at once to one count, so neither passes the limit.
        await session.refresh(organization, with_for_update=True)
        held = await session.scalar(
            select(func.count(Project.id)).where(Project.organization_id == organization.id)
        )
        if (held or 0) >= most:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"This organization has {most} projects, the most it can have. "
                "Delete one to create another.",
            )
    settings = {k: v for k, v in payload.settings.items() if k != "github"}
    # A GitHub server URL is the one GitHub setting a create keeps; the credentials go through
    # the connection route.
    given = payload.settings.get("github")
    if isinstance(given, dict) and str(given.get("base_url") or "").strip():
        try:
            checked = await checked_github_host({"github": {"base_url": given["base_url"]}})
            origin = checked.web_origin
        except HostRefused as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        if origin != GITHUB_ORIGIN:
            settings["github"] = {"base_url": origin}
    # `ProjectIn` reads a GitLab bag with no `forge` as GitLab; the stored host must agree.
    if settings.get("gitlab"):
        settings.setdefault("forge", "gitlab")
    await _gitlab_host_resolves(settings)
    settings.setdefault(EGRESS_KEY, default_hosts(await known_egress_hosts(session)))
    project = Project(
        organization_id=organization.id,
        name=payload.name,
        description=payload.description,
        github_repo=payload.github_repo,
        settings=settings,
    )
    try:
        # A savepoint, not a plain flush: an IntegrityError deactivates its transaction, and
        # unwinding the whole unit of work to report a 409 would discard the rest of the request.
        async with session.begin_nested():
            session.add(project)
            await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A project named {payload.name!r} already exists in {organization.slug!r}.",
        ) from exc
    # created_at is a server default; refresh rather than risk a lazy load from async code.
    await session.refresh(project)
    return ProjectOut.model_validate(project)


@org_router.get("/projects", response_model=list[ProjectListItem])
@needs(Permission.ORG_READ)
async def list_projects(
    session: SessionDep, organization: OrganizationDep, grant: GrantDep
) -> list[ProjectListItem]:
    """The organization's projects (`services.projects.list_projects`)."""
    sources = {
        source.project_id: source
        for source in (await session.execute(select(TicketSource))).scalars()
    }
    items: list[ProjectListItem] = []
    for row in await project_service.list_projects(session, organization.id):
        source = sources.get(row.project.id)
        items.append(
            ProjectListItem(
                **ProjectOut.model_validate(row.project).model_dump(exclude={"forge", "tracker"}),
                forge=ForgeDisplayOut(
                    **display_of(row.project, source.kind if source else None).payload()
                ),
                tracker=project_service.tracker_out(row.project, source),
                ticket_source=TicketSourceOut.model_validate(source) if source else None,
            )
        )
    if Permission.PROJECTS_READ in grant.permissions:
        return items
    return [
        item.model_copy(
            update={
                "settings": _forge_settings(item.settings),
                "ticket_source": _source_without_ref(item.ticket_source),
            }
        )
        for item in items
    ]


@org_router.get("/projects/usage", response_model=ProjectsUsageOut)
@needs(Permission.ORG_READ)
async def get_projects_usage(
    session: SessionDep, organization: OrganizationDep
) -> ProjectsUsageOut:
    """What each project has delivered and spent over its whole life: the Projects page's cards.

    Apart from the list above because the page reads it once, where the list is polled: the sums
    move once a tick at most, and the project switcher reads the list on every project page.
    """
    return await project_service.projects_usage(session, organization.id)


@router.get("/projects/{project_id}", response_model=ProjectDetail)
@needs(Permission.ORG_READ)
async def get_project(
    project_id: int,
    session: SessionDep,
    config_source: ConfigSourceOptionalDep,
    grant: GrantDep,
    settings: SettingsDep,
) -> ProjectDetail:
    """One project with everything the page can draw without asking GitHub for live state.

    This is the request the page holds its first paint for, so the repo-side probes answer
    on `GET /projects/{id}/readiness` instead. Nothing is lost by moving them: none of them can
    reach `blocked` — a live call must never be able to refuse an activation — so none of them
    decides anything the header, the tabs or the ticket table draw.
    """
    project = await _require_project(session, project_id)
    detail = await project_service.project_detail(
        session,
        project,
        config_source=config_source,
        managed=settings.runtime.e2b.managed,
        plans=load_plans(settings),
        allowed_egress=settings.runtime.allowed_egress,
        webhook_reachable=settings.webhook_reachable,
        public_base=_dashboard_base(settings),
    )
    if Permission.PROJECTS_READ in grant.permissions:
        return detail
    return _without_configuration(detail)


def _forge_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Of a project's settings, only the GitLab host the forge links need: the rest is
    configuration, for a caller who holds `projects:read`."""
    bag = settings.get("gitlab")
    base_url = bag.get("base_url") if isinstance(bag, dict) else None
    return {"gitlab": {"base_url": base_url}} if isinstance(base_url, str) else {}


def _source_without_ref(source: TicketSourceOut | None) -> TicketSourceOut | None:
    return None if source is None else source.model_copy(update={"webhook_secret_ref": None})


def _without_configuration(detail: ProjectDetail) -> ProjectDetail:
    """What a caller without `projects:read` reads: no secret names and no readiness rows.
    `blockers` stays, so the dashboard can say why nothing is admitted."""
    return detail.model_copy(
        update={
            "settings": _forge_settings(detail.settings),
            "ticket_source": _source_without_ref(detail.ticket_source),
            "secret_names": [],
            "declared_secrets": [],
            "runtime_provided_secrets": [],
            "secret_deliveries": [],
            "allowed_egress": [],
            "always_egress": [],
            "warnings": [],
            "probe_keys": [],
            "readiness": [],
        }
    )


@router.get("/projects/{project_id}/readiness", response_model=ProjectReadiness)
@needs(Permission.PROJECTS_READ)
async def get_project_readiness(
    project_id: int,
    session: SessionDep,
    read_labels: LabelReaderDep,
    read_protection: ProtectionReaderDep,
    read_access: AccessReaderDep,
    read_workflows: WorkflowsReaderDep,
    read_config_branch: ConfigBranchReaderDep,
    config_source: ConfigSourceOptionalDep,
    project_tracker: TrackerDep,
) -> ProjectReadiness:
    """The readiness rows whose verdict is a live GitHub read, off the page's critical path.

    Gathered rather than awaited in turn: serial round trips were most of what the project
    page used to wait for, and no probe reads another's answer. Nothing needs shielding — each
    already degrades to `unknown` on its own exception, which is the same contract that keeps a
    GitHub outage out of `blockers`.

    `app_access` leads for the reason it always did: it is the precondition the others fail
    anonymously without, so it turns several shrugs into one cause. When it says the repo is out
    of reach, the rest report themselves unread rather than each guessing (`behind_access`).

    Labels are read where the tickets are. A tracker that is not the code host adds a `tracker`
    row, and its two rows read through its own port, so the code host's access does not
    decide them.
    """
    project = await _require_project(session, project_id)
    versions = await _latest_process_versions(session, project_id)
    configs, _ = parse_snapshots(versions)
    read_protection = shared_protection(read_protection)
    source = await ticket_source(session, project_id)
    host = host_of(project, source)
    tracker_ref = intake_repo(project, source)
    kind = tracker_kind_of(project, source.kind if source is not None else None)
    entry = registered_trackers().get(kind)
    gitlab_client = None
    if not host.github_app:
        from orchestrator.gitlab.project_client import client_for_project

        gitlab_client = await client_for_project(session, project)
    # The probes below can wait on the forge for its full HTTP timeout. End the read-only
    # transaction first so a few slow readiness requests cannot consume the pool and hold the
    # project's database-only response behind them. `config_branch_items` reacquires a connection
    # only after its forge read, when it compares the observed head with recorded commits.
    await session.commit()
    # `protection_item`, `ci_workflows_item` and `gate_approvers_item` each return None when their
    # row is irrelevant, and the row is dropped rather than muted — see `protection_item`.
    probes, tracker_row = await asyncio.gather(
        asyncio.gather(
            gitlab_access_item(gitlab_client, project)
            if not host.github_app
            else access_item(read_access),
            config_branch_items(read_config_branch, session, config_source, project, host=host),
            label_item(read_labels, tracker_ref, configs, host=host, rule=entry.labels)
            if entry is not None and entry.code_host
            else tracker_label_item(
                project_tracker, tracker_ref, configs, host=host, entry=entry
            ),
            protection_item(read_protection, project, configs, host=host),
            ci_workflows_item(read_workflows, project, configs, host=host),
            gate_approvers_item(read_protection, project, configs, host=host),
        ),
        _no_row()
        if entry is not None and entry.code_host
        else tracker_item(project_tracker, tracker_ref, entry=entry, kind=kind),
    )
    access_row, branch_rows, label_row, protection_row, ci_row, gate_row = probes
    own_rows = [] if tracker_row is None else [tracker_row, label_row]
    rows: list[ReadinessItem] = [
        access_row,
        *own_rows,
        *behind_access(
            access_row,
            [
                *branch_rows,
                *([] if own_rows else [label_row]),
                *(row for row in (protection_row, ci_row, gate_row) if row is not None),
            ],
            project,
        ),
    ]
    return ProjectReadiness(readiness=rows, warnings=[r.detail for r in rows if r.detail])


async def _no_row() -> ReadinessItem | None:
    return None


@router.post("/projects/{project_id}/labels", response_model=LabelsCreated)
@needs(Permission.PROJECTS_MANAGE)
async def create_project_labels(
    project_id: int,
    session: SessionDep,
    read_labels: LabelReaderDep,
    write_label: LabelWriterDep,
) -> LabelsCreated:
    """Create the `factorial:*` labels the pinned process expects and the tracker does not
    define where the project's tickets are, the ticket source's reference.

    Additive and idempotent: the expected set is diffed against what the tracker already has,
    so a label someone recoloured on purpose is never touched and running this twice is a
    no-op. The names come from `all_label_palettes` and the place from the ticket source — the
    set and the place the readiness row diffs — so the button cannot create a label the
    checklist does not ask for, nor one it does not see.

    This is the only tracker-side write the configuration page offers. Branch protection has no
    equivalent by design: it needs `administration: write`, which would let the App remove the
    control that stops a bad merge reaching the default branch (`protection_item`).
    """
    project, configs = await _require_configs(session, project_id)
    source = await ticket_source(session, project_id)
    if _labels_defined_on_use(project, source):
        return LabelsCreated(created=[])
    if read_labels is None or write_label is None:
        host = host_of(project, source)
        detail = f"{host.unconfigured} {host.labels_hand}"
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)

    ref = intake_repo(project, source)
    palette = all_label_palettes(configs)
    # Read first, then write only the gap. Failing the read must not degrade into creating
    # everything — that would recolour labels the repo owner set deliberately.
    existing = await read_labels(ref)
    created: list[str] = []
    for name in sorted(set(palette) - existing):
        colour, description = palette[name]
        await write_label(ref, name, colour, description)
        created.append(name)
    return LabelsCreated(created=created)


def _labels_defined_on_use(project: Project, source: TicketSource | None) -> bool:
    """Read from the registration, so no credential is decrypted to learn it."""
    kind = tracker_kind_of(project, None if source is None else source.kind)
    entry = registered_trackers().get(kind)
    return entry is not None and entry.labels.defined_on_use


@router.patch("/projects/{project_id}", response_model=ProjectPatched)
@needs(Permission.PROJECTS_MANAGE)
async def update_project(
    project_id: int, payload: ProjectPatch, session: SessionDep
) -> ProjectPatched:
    """Partial update. Editing `github_repo` moves nothing retroactively: admitted tickets keep
    the `ticket_source` they came in through, and process versions keep the repository and sha
    they were read at. None of them is offered once the repository changes (`offered_version`),
    so a project admits nothing until a sync of the new repository; the edit writes nothing else.

    `github_repo` takes the shape of the forge the project is left on, the one every repo-side
    read goes to: a nested path only on GitLab.

    `settings.forge` is the Git source's host, and a settings write that leaves it out keeps
    the stored one. The host changes only on a paused project with no tickets and no synced
    processes, since a ticket's issue number and a snapshot's commit belong to their host; a
    project with history gets a new project instead. The change moves a GitHub or GitLab ticket
    source to the new host's issues on this repository.

    A settings write that names another GitLab server, or moves the project off GitLab, removes
    the GitLab token, webhook secret and CA stored for the old one, and `removed_secrets` says so:
    save the new server's after it.
    """
    # Not FOR UPDATE, for the reason `put_ticket_source` gives.
    project = await _require_project(session, project_id, key_share=True)
    fields = payload.model_dump(exclude_unset=True, exclude_none=True)
    source = await ticket_source(session, project_id)
    before = host_of(project, source)
    old_settings = project.settings
    if "settings" in fields:
        # The connection has its own route; a whole-object write cannot add, change or drop it.
        kept = {k: v for k, v in fields["settings"].items() if k != "github"}
        if github_bag(project):
            kept["github"] = project.settings["github"]
        # Only a write that names the host may change it: the other keys' writers leave it out.
        # A Jira project may have no host at all, and keeps none.
        carried = forge_kind_for(project, source.kind if source else None)
        if carried is not None:
            kept.setdefault("forge", carried)
        await _gitlab_host_resolves(kept)
        # After the check: what is carried was checked when it was given. Null or empty names no
        # server, which is a move.
        if "gitlab" not in kept and gitlab_bag(project):
            kept["gitlab"] = gitlab_bag(project)
        fields["settings"] = kept
    host = display_for_settings(None, fields["settings"]) if "settings" in fields else before
    moved = host.kind != before.kind
    if moved:
        if project.active:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Pause the project before you move it to {host.name}.",
            )
        tickets = await session.scalar(
            select(func.count()).select_from(Ticket).where(Ticket.project_id == project_id)
        )
        if tickets:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"This project has {tickets} ticket{'' if tickets == 1 else 's'}, so it stays "
                f"on {before.name}. Create a new project for {host.name}.",
            )
        # A snapshot is offered by repository path alone, so one read on the old host could be
        # offered again, retired or not, and pinned by the new host's first ticket.
        synced = await session.scalar(
            select(ProcessVersion.id).where(ProcessVersion.project_id == project_id).limit(1)
        )
        if synced is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"This project has processes synced from {before.name}, so it stays on "
                f"{before.name}. Create a new project for {host.name}.",
            )
    given = payload.github_repo
    if given is not None or moved:
        try:
            repo = checked_repo(
                project.github_repo if given is None else given,
                gitlab=not host.github_app,
                origin=host.origin,
            )
        except ValueError as exc:
            told = f"Give the {host.name} repository too: " if given is None else ""
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, told + as_sentence(str(exc))
            ) from exc
        if given is not None:
            fields["github_repo"] = repo
    for key, value in fields.items():
        setattr(project, key, value)
    removed: list[str] = []
    if "settings" in fields:
        left = moved and not before.github_app
        removed = await forget_moved_server(session, project, old_settings, left=left)
    if removed and source is not None and not before.github_app:
        source.webhook_verified_at = source.webhook_failed_at = None
    if moved and source is not None and is_code_host(source.kind):
        source.kind = TicketSourceKind(host.kind)
        source.external_ref = project.github_repo
        source.webhook_secret_ref = None if host.github_app else "GITLAB_WEBHOOK_SECRET"
        # Deliveries and polls seen on the old host say nothing about the new one.
        source.webhook_verified_at = source.webhook_failed_at = source.last_polled_at = None
    try:
        async with session.begin_nested():  # savepoint — see create_project
            await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A project named {fields.get('name')!r} already exists.",
        ) from exc
    await session.refresh(project)
    answer = ProjectPatched.model_validate(project)
    answer.removed_secrets = removed
    return answer


@router.put("/projects/{project_id}/active", response_model=ProjectOut)
@needs(Permission.PROJECTS_MANAGE)
async def set_project_active(
    project_id: int,
    payload: ProjectActiveIn,
    session: SessionDep,
    config_source: ConfigSourceOptionalDep,
    settings: SettingsDep,
) -> ProjectOut:
    """Turn admission on or off for a project.

    Activating a project that is not fully configured is a 409 listing what is missing, not a
    silent no-op: `active = true` with no ticket source looks switched on and admits nothing. The
    check is `blockers` on the same inputs the project page reads; the probe's degraded outcomes
    ("not checked" notes) are warnings there and simply not blockers here.

    Deactivating is always allowed and only stops admission. Tickets already in flight keep
    reconciling — dropping one mid-process would strand its branch and its PR.
    """
    project = await _require_project(session, project_id)
    if payload.active and not project.active:
        source = await ticket_source(session, project_id)
        versions = await _latest_process_versions(session, project_id)
        configs, _ = parse_snapshots(versions)
        runtimes = await named_runtimes(session, project.organization_id, configs)
        gap = await secret_gap(session, config_source, project, configs, runtimes)
        # No runtime row: an unusable Runtime blocks its own lane and no other, so it must not
        # refuse the whole project's activation (`runtime_items`).
        blocking = blockers(
            source,
            versions,
            gap.missing,
            default_or_note(project)[0],
            await github_standing(
                session, project, source, webhook_reachable=settings.webhook_reachable
            ),
        )
        if blocking:
            raise Conflict(
                "This project is not ready to activate. " + " ".join(blocking), code="not_ready"
            )
    project.active = payload.active
    await session.flush()
    await session.refresh(project)
    return ProjectOut.model_validate(project)


# ------------------------------------------------------------------------- ticket source


@router.get("/projects/{project_id}/ticket-source", response_model=TicketSourceOut)
@needs(Permission.PROJECTS_READ)
async def get_ticket_source(project_id: int, session: SessionDep) -> TicketSourceOut:
    await _require_project(session, project_id)
    source = await ticket_source(session, project_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="The project has no ticket source."
        )
    return TicketSourceOut.model_validate(source)


@router.put("/projects/{project_id}/ticket-source", response_model=TicketSourceOut)
@needs(Permission.PROJECTS_MANAGE)
async def put_ticket_source(
    project_id: int, payload: TicketSourceIn, session: SessionDep, principal: PrincipalDep
) -> TicketSourceOut:
    """Set (or replace) what the project reacts to. One source per project — the unique
    constraint on `ticket_source.project_id` — so this is an upsert, not a create.

    `last_polled_at` is the worker's column and is left alone; resetting it here would make the
    API look like it had observed something.

    A code host's issues come only from the Git source's host. A tracker that hosts no code pairs
    with either, and the Git source's host is pinned in `settings.forge`, which alone names it
    once the ticket source does not (`forge_kind_of`).

    A ticket is read where its source points, so a change of kind or reference would move it onto
    another issue with the same key. The change is refused while the project has an open ticket.
    An exited ticket is still leased, and would re-enter on the new reference's issue, so the
    change quarantines each one (decision 31) and writes nothing to either repository. A done
    ticket is never leased again. A change of kind deletes the old tracker's stored credentials.
    """
    # Locked like any project edit, so a GitHub connection save sees a moved intake repo. Not
    # FOR UPDATE: a verified webhook holds this source's row, then inserts an event naming the
    # project, and the two would deadlock.
    project = await _require_project(session, project_id, key_share=True)
    source = await ticket_source(session, project_id)
    host = host_of(project, source)
    code_host = is_code_host(payload.kind)
    if code_host and payload.kind != host.kind:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"This project's Git source is {host.name}, so its tickets come from {host.name} "
            f"Issues. Tickets from another host are not supported yet.",
        )
    # A repository's name matches in any case, as `ticket_in_code_repo` compares it.
    if source is not None and (
        source.kind != payload.kind
        or intake_repo(project, source).lower() != payload.external_ref.lower()
    ):
        open_ticket = await session.scalar(
            select(Ticket.id)
            .where(Ticket.project_id == project_id, Ticket.closed_at.is_(None))
            .limit(1)
        )
        if open_ticket is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "The ticket source stays while this project has open tickets: each one reads "
                "its issue where the source points. Finish or exit them first.",
            )
        await _quarantine_exited(
            session,
            source,
            Actor.dashboard(principal),
            moved_from=intake_repo(project, source),
            moved_to=payload.external_ref,
        )
    if source is not None and source.kind != payload.kind:
        # The old tracker's connection goes with it, as a GitHub connection's secrets go when it
        # stops being one: a row left behind is withheld from runs only while its tracker stays
        # installed.
        for name in sorted(tracker_credentials(str(source.kind))):
            await store.delete(session, project_id, name)
        source.tracker_webhook_verified_at = source.tracker_webhook_failed_at = None
    if not code_host and forge_kind_for(project, payload.kind) != host.kind:
        project.settings = {**(project.settings or {}), "forge": host.kind}
    if source is None:
        source = TicketSource(project_id=project_id, kind=payload.kind)
        session.add(source)
    else:
        source.kind = payload.kind
    source.external_ref = payload.external_ref
    source.webhook_secret_ref = payload.webhook_secret_ref
    await session.flush()
    await session.refresh(source)
    return TicketSourceOut.model_validate(source)


async def _quarantine_exited(
    session: AsyncSession, source: TicketSource, actor: Actor, *, moved_from: str, moved_to: str
) -> None:
    """Take `source`'s exited tickets out of the loop, one `ticket_quarantined` each. The loop's
    courtesy comment (`loop._announce_quarantine`) follows only a quarantine it stamps itself,
    so nothing is written on either repository."""
    exited = await session.scalars(
        select(Ticket)
        .where(
            Ticket.ticket_source_id == source.id,
            Ticket.status == TicketStatus.EXITED,
            Ticket.quarantined_at.is_(None),
        )
        .order_by(Ticket.id)
    )
    for ticket in exited.all():
        ticket.quarantined_at = func.now()
        await append(
            session,
            type=EventType.TICKET_QUARANTINED,
            project_id=ticket.project_id,
            ticket_id=ticket.id,
            step_run_id=None,
            **actor.fields(),
            reason="ticket_source_moved",
            moved_from=moved_from,
            moved_to=moved_to,
            error=f"The ticket source moved from {moved_from} to {moved_to} after this ticket "
            "exited, so Factorial stopped picking it up. Requeue re-enters the ticket on the "
            f"issue with the same key in {moved_to}.",
        )
    await session.flush()


# ----------------------------------------------------------------------- github connection


def _dashboard_base(settings: Settings) -> str:
    return settings.dashboard_url or APP_PREFIX


@secret_router.get("/projects/{project_id}/github-connection", response_model=GitHubConnectionOut)
@needs(Permission.PROJECTS_READ)
async def get_github_connection(
    project_id: int, session: SessionDep, settings: SettingsDep
) -> GitHubConnectionOut:
    project = await _require_project(session, project_id)
    return await connection_service.connection_out(
        session, project, base_url=_dashboard_base(settings)
    )


@secret_router.put("/projects/{project_id}/github-connection", response_model=GitHubConnectionOut)
@needs(Permission.PROJECTS_MANAGE)
async def put_github_connection(
    project_id: int,
    payload: GitHubConnectionIn,
    session: SessionDep,
    settings: SettingsDep,
    client_for: ConnectionClientDep,
    principal: PrincipalDep,
    person: DashboardPersonDep,
) -> GitHubConnectionOut:
    """Save the project's GitHub credentials. The credential is tried against GitHub first, so
    a saved connection always has its bot login and its installations. Secrets are write-only: a
    blank one keeps what is stored, and no read returns one. Mode `factorial` stores no credential
    and needs the caller's own sign-in to GitHub, which no token stands in for."""
    project = await _require_project(session, project_id)
    return await connection_service.save_github_connection(
        session,
        project,
        payload,
        client_for=client_for,
        by=principal,
        base_url=_dashboard_base(settings),
        shared_app=settings.github_app,
        person=person,
    )


# ---------------------------------------------------------------------- tracker connection


async def _connected_tracker(session: AsyncSession, project: Project) -> TrackerEntry:
    """The project's tracker, when its connection is stored here: a code host's is set on Git
    source, and a tracker that is not installed declares nothing to store."""
    kind = await tracker_kind_for(session, project)
    entry = registered_trackers().get(kind)
    if entry is None:
        raise Conflict(f"No tracker named {kind} is installed on this deployment.")
    if entry.code_host:
        raise Conflict(f"{entry.name}'s connection is set on Git source.")
    return entry


def _tracker_bag(project: Project, entry: TrackerEntry) -> dict[str, object]:
    if entry.settings is None or not isinstance(project.settings, dict):
        return {}
    bag = project.settings.get(entry.settings.key)
    return dict(bag) if isinstance(bag, dict) else {}


async def _tracker_connection_out(
    session: AsyncSession, project: Project, entry: TrackerEntry, settings: Settings
) -> TrackerConnectionOut:
    stored = set(await store.list_names(session, project.id))
    return TrackerConnectionOut(
        kind=entry.kind,
        stored={name: name in stored for name in sorted(entry.credentials)},
        settings=_tracker_bag(project, entry),
        webhook_url=tracker_webhook_url(_dashboard_base(settings), project.id, entry),
    )


@secret_router.get(
    "/projects/{project_id}/tracker-connection", response_model=TrackerConnectionOut
)
@needs(Permission.PROJECTS_READ)
async def get_tracker_connection(
    project_id: int, session: SessionDep, settings: SettingsDep
) -> TrackerConnectionOut:
    project = await _require_project(session, project_id)
    return await _tracker_connection_out(
        session, project, await _connected_tracker(session, project), settings
    )


@secret_router.put(
    "/projects/{project_id}/tracker-connection", response_model=TrackerConnectionOut
)
@needs(Permission.PROJECTS_MANAGE)
async def put_tracker_connection(
    project_id: int, payload: TrackerConnectionIn, session: SessionDep, settings: SettingsDep
) -> TrackerConnectionOut:
    """Store the credentials of a tracker that is not the project's code host, every one at
    once. Write-only, as a GitHub connection's are: no read returns a value. None reaches a run
    (`TrackerPort.withheld_secrets`), so a run asks Factorial to act on the tracker for it.

    A tracker that keeps non-secret settings checks their shape, then asks the tracker whether the
    credentials work, before anything is stored: a refused connection stores nothing."""
    project = await _require_project(session, project_id)
    entry = await _connected_tracker(session, project)
    values = {name: value.get_secret_value() for name, value in payload.values.items()}
    if set(values) != entry.credentials or not all(value.strip() for value in values.values()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{entry.name}'s connection takes {', '.join(sorted(entry.credentials))}, each with "
            "a value.",
        )
    bag: dict[str, object] | None = None
    if entry.settings is not None:
        given = payload.settings if payload.settings is not None else _tracker_bag(project, entry)
        try:
            checked = entry.settings.check(given)
            bag = await entry.settings.connect(checked, payload.values)
        except (ValueError, ConnectionRefused) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
        except Exception as exc:
            if host_failure(exc) is None:
                raise
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"{entry.name} did not answer the connection check."
            ) from None
    for name, value in values.items():
        await store.put(session, project.id, name, value)
    if entry.settings is not None and bag is not None:
        project.settings = {**(project.settings or {}), entry.settings.key: bag}
    return await _tracker_connection_out(session, project, entry, settings)


@router.get("/trackers", response_model=list[TrackerOut])
@needs(SIGNED_IN)
async def list_trackers() -> list[TrackerOut]:
    """The installed trackers, as the ticket-source form draws them: which hold code, what a
    reference looks like, and what a connection takes. No project is needed."""
    return [_tracker_out(entry) for _, entry in sorted(registered_trackers().items())]


def _tracker_out(entry: TrackerEntry) -> TrackerOut:
    spec = entry.settings
    return TrackerOut(
        kind=entry.kind,
        name=entry.name,
        code_host=entry.code_host,
        ref_label=entry.ref_label,
        ref_example=entry.ref_example,
        credentials=sorted(entry.credentials),
        settings_key=None if spec is None else spec.key,
        fields=[]
        if spec is None
        else [
            SettingFieldOut(
                name=field.name,
                label=field.label,
                kind=field.kind,
                required=field.required,
                help=field.help,
                choices=list(field.choices),
                default=field.default,
            )
            for field in spec.fields
        ],
        webhook=entry.webhook is not None,
        webhook_credential=entry.webhook_credential,
        max_assignees=entry.max_assignees,
        labels_defined_on_use=entry.labels.defined_on_use,
    )


# ------------------------------------------------------------------------------- secrets


@secret_router.put(
    "/projects/{project_id}/secrets/{name}",
    response_model=SecretName,
    # Name only in the response; there is no read-back endpoint. Values leave the store exactly
    # once, into an agent run at spawn time (design.md §7.1).
    response_model_exclude_none=True,
)
@needs(Permission.PROJECTS_MANAGE)
async def put_secret(
    project_id: int,
    name: str,
    payload: SecretValueIn,
    session: SessionDep,
    settings: SettingsDep,
) -> SecretName | JSONResponse:
    # The body is a plaintext credential: never log, echo, or put it in an event (design.md §7.1).
    refuse_bad_name(name, "secret")
    _refuse_connection_secret(name)
    # The GitLab ones wait for a move of the server under way, which removes them.
    project = await _require_project(session, project_id, key_share=name in SERVER_SECRETS)
    try:
        delivery = _delivery(project, payload, deployment=settings.runtime.allowed_egress)
    except _HostRefused as exc:
        return _host_refused(exc)
    await store.put(session, project_id, name, payload.value, delivery)
    return SecretName(name=name)


def _refuse_connection_secret(name: str) -> None:
    """A connection's credential is written only by its connection route. Any registered
    tracker's, on every project: a row a former ticket source left is still a tracker's
    credential, and the generic route would put it within a run's reach."""
    if name in CONNECTION_SECRETS:
        raise Conflict(f"{name} is the GitHub connection's. Set it on Git source.")
    tracker = credential_tracker(name)
    if tracker is not None:
        raise Conflict(f"{name} is the {tracker.name} connection's. Set it on Tickets.")


@router.patch("/projects/{project_id}/secrets/{name}", response_model=SecretDeliveryOut)
@needs(Permission.PROJECTS_MANAGE)
async def patch_secret_delivery(
    project_id: int,
    name: str,
    payload: SecretDeliveryIn,
    session: SessionDep,
    settings: SettingsDep,
) -> SecretDeliveryOut | JSONResponse:
    """Change how a run is supplied a stored secret without writing its value again."""
    _refuse_connection_secret(name)
    project = await _require_project(session, project_id)
    try:
        delivery = _delivery(project, payload, deployment=settings.runtime.allowed_egress)
    except _HostRefused as exc:
        return _host_refused(exc)
    if not await store.set_delivery(session, project_id, name, delivery):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} has no secret named {name!r}.",
        )
    return _delivery_rows({name: delivery})[0]


def _host_refused(exc: _HostRefused) -> JSONResponse:
    # Coded, so the page puts it on the host field rather than under the whole form.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"code": "egress_host", "detail": as_sentence(str(exc))},
    )


class _HostRefused(ValueError):
    """A header delivery's host this project may not send a secret to."""


#: Hosts whose credential factorial sets itself: a project secret's header never rides them.
_FACTORIAL_HOSTS = ("github.com", "githubusercontent.com")


def _delivery(
    project: Project, payload: SecretDeliveryIn, *, deployment: Sequence[str]
) -> store.Delivery:
    """How a write asks for the secret to be supplied. A header goes only to an egress host the
    operator permits, the project's or the deployment's, and never the repo (decision 75)."""
    if payload.sandbox_delivery == "env":
        return store.Delivery(mode="env")
    assert payload.egress_host is not None and payload.egress_header is not None
    try:
        allowed = (*deployment, *egress_allowlist(project.settings))
    except SettingsInvalid as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=as_sentence(str(exc))
        ) from exc
    try:
        (host,) = egress_hosts([payload.egress_host], source="egress_host")
    except SettingsInvalid as exc:
        raise _HostRefused(str(exc)) from exc
    if host.startswith("*."):
        raise _HostRefused(f"{host} is a wildcard. Name the one host the header goes to.")
    forges = {
        urlsplit(found.web_origin).hostname
        for found in (
            github_host(project.settings),
            forge_host_for_settings("gitlab", project.settings),
        )
    }
    if host in forges or any(
        host == domain or host.endswith(f".{domain}") for domain in _FACTORIAL_HOSTS
    ):
        raise _HostRefused(
            f"{host} receives the run's own forge credential, so a project secret cannot be "
            "sent to it."
        )
    if not egress_covers(allowed, host):
        raise _HostRefused(
            f"{host} is not one of this project's egress hosts. Add it under Egress hosts on the "
            "Runtime page first."
        )
    return store.Delivery(mode="header", host=host, header=payload.egress_header)


@router.get("/projects/{project_id}/secrets", response_model=SecretList)
@needs(Permission.PROJECTS_READ)
async def list_secrets(project_id: int, session: SessionDep) -> SecretList:
    """Names and sandbox deliveries; `orchestrator.secrets.store` has no "list values" call."""
    await _require_project(session, project_id)
    # A connection's secrets are set and shown where the connection is, never on the Secrets
    # page.
    hidden = CONNECTION_SECRETS | every_tracker_credential()
    return SecretList(
        names=[n for n in await store.list_names(session, project_id) if n not in hidden],
        deliveries=_delivery_rows(
            {
                n: d
                for n, d in (await store.deliveries(session, project_id)).items()
                if n not in hidden
            }
        ),
    )


def _delivery_rows(deliveries: Mapping[str, store.Delivery]) -> list[SecretDeliveryOut]:
    return [
        SecretDeliveryOut(name=name, mode=d.mode, host=d.host, header=d.header)
        for name, d in deliveries.items()
    ]


@router.delete("/projects/{project_id}/secrets/{name}", status_code=status.HTTP_204_NO_CONTENT)
@needs(Permission.PROJECTS_MANAGE)
async def delete_secret(project_id: int, name: str, session: SessionDep) -> Response:
    """The Secrets page's Remove and Remove copy, and `scripts/migrate-vendor-keys.py` for a copy
    of a key the runtime now provides (decision 36). The row's delivery goes with it."""
    _refuse_connection_secret(name)
    await _require_project(session, project_id)
    if not await store.delete(session, project_id, name):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} has no secret named {name!r}.",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------- process versions


@router.post(
    "/projects/{project_id}/process-versions/sync",
    response_model=ProcessSyncOut,
    status_code=status.HTTP_201_CREATED,
)
@needs(Permission.PROJECTS_MANAGE)
async def sync_process_versions(
    session: SessionDep,
    config_source: ConfigSourceDep,
    payload: ProcessVersionSyncIn,
    project_id: int = Path(ge=1),
) -> ProcessSyncOut:
    """Read every process the repo offers out of `.factorial/` and snapshot them at ONE sha.

    `ref` is resolved to a concrete sha before anything is read, and that one sha identifies every
    snapshot and pins every `agent` row the processes reference — a process and its agents move
    together or not at all (design.md §2.8). One outcome per lane comes back: `created` (this lane
    had not been read at that commit), `unchanged` (it had), or `retired` (its file is gone from
    this commit).

    `unchanged` is what makes this route usable with several lanes: a commit touching one lane
    leaves every other lane at a commit this project already holds. It needs no content
    comparison to be certain, because a sha is immutable. The row still becomes current again,
    which is how re-syncing an older commit rolls a lane back; tickets in flight hold their own
    `process_version.agent_pins` (revision 0013) and do not move.

    A commit that retires the lane `project.settings.default_process` names no longer fails the
    call: the default moves to a lane the commit offers and `default_process_moved` says so. A
    project whose default names nothing admits no unlabelled issue, and the page cannot re-point
    a setting at a lane the repo has just deleted, so refusing left nothing an operator could do.

    A parse error still fails the whole call — a folder that does not parse is not a partial
    state worth committing. This endpoint's repo I/O is the request itself, so it fails closed
    where the readiness probes degrade. A GitLab project reads that repo through GitLab, not
    the GitHub App. No ticket already in flight changes.
    """
    project = await _require_project(session, project_id)
    return _sync_out(
        await config_service.sync_config(session, config_source, project, ref=payload.ref)
    )


def _sync_out(synced: SyncedConfig) -> ProcessSyncOut:
    result = synced.result
    return ProcessSyncOut(
        sha=result.sha,
        results=[
            ProcessSyncResultOut(
                process=entry.process_key,
                outcome=entry.outcome,
                version_id=entry.row.id if entry.row is not None else None,
            )
            for entry in result.results
        ],
        agent_warnings=synced.agent_warnings,
        default_process_moved=(
            None
            if result.default_moved is None
            else DefaultProcessMovedOut(
                previous=result.default_moved.previous, now=result.default_moved.now
            )
        ),
    )


@router.get("/projects/{project_id}/processes", response_model=list[ProcessSummary])
@needs(Permission.PROJECTS_READ)
async def list_processes(project_id: int, session: SessionDep) -> list[ProcessSummary]:
    """One row per AVAILABLE lane — what the Process config page lists, and what a
    `factorial:process:<key>` label may name."""
    project = await _require_project(session, project_id)
    versions = await _latest_process_versions(session, project_id)
    return process_summaries(
        versions,
        default=default_or_note(project)[0],
        adopted=await adopters(session, project_id),
    )


@router.patch("/projects/{project_id}/permits", response_model=ProjectOut)
@needs(Permission.PROJECTS_MANAGE)
async def change_permits(
    project_id: int, payload: PermitsChange, session: SessionDep
) -> ProjectOut:
    """Add and remove E2B runtime and egress-host permits against the settings as they stand.

    The row is locked for the read-modify-write, so two changes in flight both land. The result
    is checked as `PATCH /projects/{id}` checks a whole settings object.
    """
    project = await _require_project(session, project_id, for_update=True)
    settings = dict(project.settings)
    for key, change in (
        (RUNTIME_KEY, payload.runtime_allowlist),
        (EGRESS_KEY, payload.egress_allowlist),
    ):
        if change is None:
            continue
        current = settings.get(key)
        entries = [e for e in current if isinstance(e, str)] if isinstance(current, list) else []
        added = [e.strip().lower() if key == EGRESS_KEY else e for e in change.add]
        removed = {e.strip().lower() if key == EGRESS_KEY else e for e in change.remove}
        settings[key] = [e for e in dict.fromkeys([*entries, *added]) if e not in removed]
    try:
        settings = _change_egress_notes(settings, payload.egress_notes)
        validate_settings(settings)
    except SettingsInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    project.settings = settings
    await session.flush()
    await session.refresh(project)
    return ProjectOut.model_validate(project)


def _change_egress_notes(
    settings: dict[str, Any], change: NotesChange | None
) -> dict[str, Any]:
    """Apply `change`, then drop the note of every host the list no longer holds, so removing
    a host takes its note with it. A note this request sets on a host the list lacks is refused
    rather than dropped."""
    hosts = settings.get(EGRESS_KEY)
    if not isinstance(hosts, list):
        hosts = []
    listed = {h.strip().lower() for h in hosts if isinstance(h, str)}
    if change is not None:
        unlisted = sorted({h.strip().lower() for h in change.set} - listed)
        if unlisted:
            raise SettingsInvalid(
                f"No note can be set on {', '.join(unlisted)}: the egress list lacks it."
            )
    current = settings.get(EGRESS_NOTES_KEY)
    notes = dict(current) if isinstance(current, dict) else {}
    if change is not None:
        for host in change.remove:
            notes.pop(host.strip().lower(), None)
        for host, note in change.set.items():
            key = host.strip().lower()
            if note.strip():
                notes[key] = note.strip()
            else:
                notes.pop(key, None)
    return without_stale_notes({**settings, EGRESS_NOTES_KEY: notes})


async def _people_tracker(
    session: AsyncSession, project_id: int
) -> tuple[Project, TrackerEntry | None, str]:
    """The project, its tracker's registration and the ticket source's reference, refusing a
    tracker that is the code host: its people are its logins, which a person types."""
    project = await _require_project(session, project_id)
    kind = await tracker_kind_for(session, project)
    if people_of(project, kind).identity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"This project's tickets are on {display_of(project, kind).name}, which is also its "
            "code host, so its people are its logins.",
        )
    ref = intake_repo(project, await ticket_source(session, project_id))
    return project, registered_trackers().get(kind), ref


@router.get("/projects/{project_id}/tracker-users", response_model=TrackerUsersOut)
@needs(Permission.PROJECTS_READ)
async def list_tracker_users(
    project_id: int, session: SessionDep, tracker: TrackerDep
) -> TrackerUsersOut:
    """The map, each tracker user with the name the tracker gives it. The names are a courtesy:
    a tracker that is not connected, fails or is slow leaves them None, and the map still
    lists."""
    project, _, ref = await _people_tracker(session, project_id)
    stored = project.settings.get(TRACKER_USERS_KEY)
    pairs = sorted(
        (login, user)
        for login, user in (stored.items() if isinstance(stored, dict) else ())
        if isinstance(login, str) and isinstance(user, str)
    )
    names: Mapping[str, str] = {}
    if tracker is not None and pairs:
        try:
            names = await asyncio.wait_for(
                tracker.name_people(ref, [user for _, user in pairs]), TRACKER_TIMEOUT_SECONDS
            )
        except Exception as exc:
            log.warning(
                "naming the tracker users of project %s failed (%s)",
                project_id,
                type(exc).__name__,
            )
    return TrackerUsersOut(
        entries=[
            TrackerUserOut(login=login, user=user, name=names.get(user)) for login, user in pairs
        ]
    )


@router.get("/projects/{project_id}/tracker-users/search", response_model=list[TrackerPersonOut])
@needs(Permission.PROJECTS_MANAGE)
async def search_tracker_users(
    project_id: int,
    session: SessionDep,
    tracker: TrackerDep,
    q: Annotated[str, Query(min_length=1, max_length=100)],
) -> list[TrackerPersonOut]:
    """People the tracker can assign at the ticket source whose name matches `q`, for the map's
    editor."""
    _, entry, ref = await _people_tracker(session, project_id)
    if tracker is None or entry is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "This project's tracker is not connected."
        )
    try:
        found = await asyncio.wait_for(tracker.find_people(ref, q), TRACKER_TIMEOUT_SECONDS)
    except Exception as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"{tracker_unanswered(entry, exc)}."
        ) from None
    return [TrackerPersonOut(id=person.id, name=person.name) for person in found]


@router.patch("/projects/{project_id}/tracker-users", response_model=ProjectOut)
@needs(Permission.PROJECTS_MANAGE)
async def change_tracker_users(
    project_id: int, payload: TrackerUsersChange, session: SessionDep
) -> ProjectOut:
    """Give code-host logins their users on the project's tracker, and take them away, against
    the map as it stands (`adapters.people`). The row is locked, as `change_permits` locks it.

    Refused for a tracker that is also the code host, whose users are its logins. Refused too
    when two logins would name one tracker user: the tracker's first assignee is read back as
    one login, `{ticket_owner}`, who approves gates.
    """
    project = await _require_project(session, project_id, for_update=True)
    kind = await tracker_kind_for(session, project)
    if people_of(project, kind).identity:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"This project's tickets are on {display_of(project, kind).name}, which is also its "
            "code host, so each login is already its own tracker user.",
        )
    stored = project.settings.get(TRACKER_USERS_KEY)
    current = stored if isinstance(stored, dict) else {}
    dropped = {login.strip().casefold() for login in (*payload.remove, *payload.set)}
    users = {
        login: user
        for login, user in current.items()
        if not (isinstance(login, str) and login.casefold() in dropped)
    }
    users.update({login.strip(): user.strip() for login, user in payload.set.items()})
    try:
        checked = checked_tracker_users(users)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, as_sentence(str(exc))) from exc
    settings = dict(project.settings)
    if checked:
        settings[TRACKER_USERS_KEY] = checked
    else:
        settings.pop(TRACKER_USERS_KEY, None)
    project.settings = without_stale_notes(settings)
    await session.flush()
    await session.refresh(project)
    return ProjectOut.model_validate(project)


@router.put("/projects/{project_id}/default-process", response_model=ProjectOut)
@needs(Permission.PROJECTS_MANAGE)
async def set_default_process(
    project_id: int, payload: DefaultProcessIn, session: SessionDep
) -> ProjectOut:
    """Choose the lane an issue enters when it carries no `factorial:process:<key>` label.

    A settings write, not a repo edit: the default is operator state Postgres owns, because
    `.factorial/` is the folder agents write to and a repo-side default would let an agent
    redirect every future ticket by renaming a file (design.md §7.5). Promoting a lane therefore
    renames nothing and retires nothing — both lanes keep their version series.

    `null` clears it, which is allowed: a project with lanes and no default simply requires every
    issue to carry a process label.
    """
    project = await _require_project(session, project_id, for_update=True)
    settings = dict(project.settings)
    if payload.process_key is None:
        settings.pop(DEFAULT_KEY, None)
    else:
        available = {v.process_key for v in await _latest_process_versions(session, project_id)}
        if payload.process_key not in available:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"{payload.process_key!r} is not a process this project offers "
                    f"({', '.join(sorted(available)) or 'none'}). Sync it from the repository "
                    "first."
                ),
            )
        settings[DEFAULT_KEY] = payload.process_key
    project.settings = without_stale_notes(settings)
    await session.flush()
    await session.refresh(project)
    return ProjectOut.model_validate(project)


@router.get("/projects/{project_id}/pending", response_model=list[PendingIssueOut])
@needs(Permission.ORG_READ)
async def list_pending_issues(
    project_id: int, session: SessionDep, github_for: GitHubForDep
) -> list[PendingIssueOut]:
    """Every open issue the admission pass declines, and why — recomputed, never read back.

    A refusal has to read as *current*. The append-only log answers "what happened"; an operator
    waiting on their issue is asking "is this still true", and only a fresh pass can answer that
    (`worker.admission.pending_issues`, the same code the worker admits with, so the page can
    never show a reason the worker does not act on).
    """
    project = await _require_project(session, project_id)
    source = await ticket_source(session, project_id)
    if source is None:
        return []
    from orchestrator.worker.admission import pending_bound

    bindings = await read_bindings(session, project, github_for)
    if bindings is None:
        return []

    return [
        PendingIssueOut(
            external_key=row.external_key,
            title=row.title,
            process_key=row.process_key,
            reason=row.reason,
            detail=row.detail,
            awaiting=list(row.awaiting),
            needs=list(row.needs),
        )
        for row in await pending_bound(session, project, source, bindings)
    ]


@router.get("/projects/{project_id}/process-versions", response_model=list[ProcessVersionOut])
@needs(Permission.PROJECTS_READ)
async def list_process_versions(project_id: int, session: SessionDep) -> list[ProcessVersionOut]:
    """Every snapshot of every lane, the current one first within each lane (`activated_at`).
    Bodies are omitted — a snapshot is large and rarely wanted. Retired lanes are listed too:
    history stays readable, and `retired_at` is what says the lane is no longer selectable."""
    await _require_project(session, project_id)
    rows = (
        (
            await session.execute(
                select(ProcessVersion)
                .where(ProcessVersion.project_id == project_id)
                .order_by(
                    ProcessVersion.process_key,
                    ProcessVersion.activated_at.desc(),
                    ProcessVersion.id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    adopted = await adopters(session, project_id)
    return [
        ProcessVersionOut.model_validate(row).model_copy(
            update={"adopted_by": adopted.get(row.source_commit_sha)}
        )
        for row in rows
    ]


@router.get(
    "/projects/{project_id}/process-versions/{version_id}",
    response_model=ProcessVersionDetailOut,
)
@needs(Permission.PROJECTS_READ)
async def get_process_version(
    project_id: int, version_id: int, session: SessionDep
) -> ProcessVersionDetailOut:
    """One version with its snapshot — what a builder loads to show or start from."""
    await _require_project(session, project_id)
    row = await _require_version(session, project_id, version_id)
    adopted = await adopters(session, project_id)
    return ProcessVersionDetailOut.model_validate(row).model_copy(
        update={"adopted_by": adopted.get(row.source_commit_sha)}
    )


@router.get(
    "/projects/{project_id}/process-versions/{version_id}/raw",
    response_model=ProcessVersionRawOut,
)
@needs(Permission.PROJECTS_READ)
async def get_process_version_raw(
    project_id: int,
    version_id: int,
    session: SessionDep,
    config_source: ConfigSourceOptionalDep,
) -> ProcessVersionRawOut:
    """The version as editable YAML. Prefers the repo file at the pinned commit — the stored
    snapshot is comment-stripped, and an editor prefilled from it would silently discard what
    a human wrote in the file.
    """
    await _require_project(session, project_id)
    row = await _require_version(session, project_id, version_id)
    if config_source is not None:
        path = ""
        try:
            path = config_source.process_path(row.process_key)
            text = await config_source.read_process_text(
                row.source_repo, path, row.source_commit_sha
            )
        except (ContentsNotFound, ConfigError) as exc:
            if not config_service.is_missing(exc):
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Factorial couldn't read the pinned process file from "
                    f"{row.source_repo}. Try again.",
                ) from exc
            missing = await config_service.pinned_file_missing(
                config_source, row.source_repo, path, row.source_commit_sha
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=missing.message
            ) from exc
        except Exception as exc:
            # Loud, not degraded: an editor seeded from the comment-stripped snapshot would
            # delete every hand-written comment on its next PR — the loss this route exists
            # to prevent.
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Factorial couldn't read the pinned process file from {row.source_repo}. "
                "Try again.",
            ) from exc
        return ProcessVersionRawOut(content=text, source="repo")
    return ProcessVersionRawOut(content=dump_config_yaml(row.content), source="snapshot")


@router.get(
    "/projects/{project_id}/process-versions/{version_id}/files",
    response_model=ConfigFilesOut,
)
@needs(Permission.PROJECTS_READ)
async def list_process_version_files(
    project_id: int, version_id: int, session: SessionDep, source: ConfigSourceDep
) -> ConfigFilesOut:
    """The whole `.factorial/` folder at this version's pinned commit.

    The configuration explorer's listing. Scoped to the pin rather than to the `factorial` head
    because the pin is what tickets admitted under this version actually run; drift against the
    head is reported per file so an operator can see what a sync would pick up.
    """
    await _require_project(session, project_id)
    row = await _require_version(session, project_id, version_id)
    config, _ = parse_snapshot(row)
    try:
        inventory = await config_inventory(
            source, row.source_repo, pinned_sha=row.source_commit_sha, config=config
        )
    except _UNREADABLE as exc:
        raise _version_unreadable(row, exc) from exc
    return ConfigFilesOut(
        config_dir=inventory.config_dir,
        pinned_sha=inventory.pinned_sha,
        head_sha=inventory.head_sha,
        files=[
            ConfigFileOut(path=f.path, kind=f.kind, drift=f.drift, warning=f.warning, sha=f.sha)
            for f in inventory.files
        ],
    )


@router.get(
    "/projects/{project_id}/process-versions/{version_id}/files/{path:path}",
    response_model=ConfigFileContentOut,
)
@needs(Permission.PROJECTS_READ)
async def read_process_version_file(
    project_id: int, version_id: int, path: str, session: SessionDep, source: ConfigSourceDep
) -> ConfigFileContentOut:
    """One config file's text at the pinned commit.

    `path` must be a member of the listing this route recomputes for itself, which is the same
    containment rule `scaffold.assemble` enforces on the write side and for the same reason: a
    path the caller supplies must never be the thing that decides what gets read. Membership,
    not a prefix test — `.factorial/../.github/workflows/ci.yml` starts with the config folder
    and is not in it.
    """
    await _require_project(session, project_id)
    row = await _require_version(session, project_id, version_id)
    try:
        listed = {e.path for e in await source.list_files(row.source_repo, row.source_commit_sha)}
    except _UNREADABLE as exc:
        raise _version_unreadable(row, exc) from exc
    if path not in listed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{path} is not in the config folder at {row.source_commit_sha[:7]}.",
        )
    try:
        content = await source.read_file(row.source_repo, path, row.source_commit_sha)
    except (AppNotInstalled, GitLabError) as exc:
        raise _version_unreadable(row, exc) from exc
    except ContentsNotFound as exc:  # listed a moment ago, so this is a genuine read failure
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Factorial couldn't read {path} from the repository. Try again.",
        ) from exc
    return ConfigFileContentOut(path=path, content=content)


#: What reading a repository the project has left can answer: the App uninstalled from its owner,
#: or the repository deleted or taken out of the App's selection (a 404 on its tree, or GitLab's
#: own refusal).
_UNREADABLE: Final = (AppNotInstalled, ContentsNotFound, GitLabError)


def _version_unreadable(row: ProcessVersion, exc: Exception) -> HTTPException:
    """A version reads the repository it came from, which may be one the App has since left: an
    answer about that repository, not this server failing."""
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=f"Factorial couldn't read {row.source_repo}, where this process version came "
        f"from. {as_sentence(str(exc))}",
    )


def _agent_detail(resolution: AgentResolution) -> AgentDetailOut:
    manifest = resolution.manifest
    if manifest is None:
        return AgentDetailOut(name=resolution.name, warning=resolution.reason)
    return AgentDetailOut(
        name=resolution.name,
        model=manifest.model,
        max_turns=manifest.limits.max_turns,
        skills_local=list(manifest.skills.local),
        skills_shared=list(manifest.skills.shared),
        mcp=list(manifest.mcp_names),
        secrets=[declaration.key for declaration in manifest.secrets],
        permissions=(
            None
            if manifest.permissions is None
            else manifest.permissions.model_dump(exclude_none=True)
        ),
    )


@router.get(
    "/projects/{project_id}/process-versions/{version_id}/agents",
    response_model=list[AgentDetailOut],
)
@needs(Permission.PROJECTS_READ)
async def list_process_version_agents(
    project_id: int, version_id: int, session: SessionDep, source: ConfigSourceDep
) -> list[AgentDetailOut]:
    """Every agent this version's process names, read at its pinned commit."""
    await _require_project(session, project_id)
    row = await _require_version(session, project_id, version_id)
    config, _ = parse_snapshot(row)
    if config is None:
        return []
    resolved = await resolve_agents(source, row.source_repo, row.source_commit_sha, config)
    return [_agent_detail(resolution) for resolution in resolved]


@router.get("/projects/{project_id}/labels", response_model=LabelsListOut)
@needs(Permission.PROJECTS_READ)
async def list_project_labels(
    project_id: int, session: SessionDep, read_labels: LabelReaderDep
) -> LabelsListOut:
    """Every label the pinned process reads or writes, with its role — and, when the tracker
    can be read, whether it defines it where the tickets are. The same palette and place the
    create endpoint writes to."""
    project, configs = await _require_configs(session, project_id)
    source = await ticket_source(session, project_id)
    ref = intake_repo(project, source)
    existing: frozenset[str] | None = None
    if read_labels is not None and not _labels_defined_on_use(project, source):
        try:
            existing = await read_labels(ref)
        except Exception:  # same degrade contract as the readiness row: unknown, never a 500
            log.warning("label read failed for %s; listing as unverified", ref)
    palette = all_label_palettes(configs)
    return LabelsListOut(
        labels=[
            LabelSpecOut(
                name=name,
                color=color,
                description=description,
                exists=None if existing is None else name in existing,
            )
            for name, (color, description) in sorted(palette.items())
        ]
    )


@router.post(
    "/projects/{project_id}/process-versions/validate",
    response_model=ProcessValidateOut,
)
@needs(Permission.PROJECTS_READ)
async def validate_process(
    project_id: int, payload: ProcessValidateIn, session: SessionDep
) -> ProcessValidateOut:
    """Validate raw `process.yaml` text without storing anything.

    Always 200 with a verdict: a config problem is this endpoint's RESULT, not a request error.
    Errors are the parser's (the config is unusable); warnings are the lint layer's (it parses
    green and would misbehave — see `orchestrator.config.lint`).
    """
    await _require_project(session, project_id)
    # Any member may send text, and parsing it is pure-Python CPU: off the loop every tenant
    # shares.
    return await asyncio.to_thread(_validate_text, payload.content, project_id)


def _validate_text(content: str, project_id: int) -> ProcessValidateOut:
    try:
        config = parse_process(content, origin=f"project {project_id} (unsaved)")
    except ConfigError as exc:
        issues = [
            ConfigIssueOut(
                message=issue.message, where=issue.where, line=issue.line, end_line=issue.end_line
            )
            for issue in locate_issues(content, exc.issues)
        ]
        return ProcessValidateOut(valid=False, errors=[exc.detail], issues=issues)
    return ProcessValidateOut(
        valid=True,
        warnings=_located_warnings(content, lint_process(config)),
        content=config.model_dump(mode="json", by_alias=True, exclude_none=True),
    )


def _located_warnings(text: str, warnings: list[LintWarning]) -> list[LocatedWarningOut]:
    locator = Locator(text)
    located = []
    for warning in warnings:
        span = locator.lines(parse_loc(warning.loc))
        line, end_line = span if span is not None else (None, None)
        located.append(LocatedWarningOut(**warning.model_dump(), line=line, end_line=end_line))
    return located


def _file_out(file: FileProposal) -> FileProposalOut:
    return FileProposalOut(
        path=file.path,
        body=file.body,
        component=file.component,
        kind=file.kind,
        variant=file.variant,
        version=file.version,
        facts=dict(file.facts),
        present_in_repo=file.present_in_repo,
    )


def _component_out(component: ComponentProposal) -> ComponentOut:
    return ComponentOut(
        name=component.name,
        kind=component.kind,
        variants=[
            VariantOfferOut(
                variant=v.variant,
                summary=v.summary,
                offered=v.offered,
                default_on=v.default_on,
                reason=v.reason,
                paths=list(v.paths),
            )
            for v in component.variants
        ],
        present_in_repo=component.present_in_repo,
        referenced=component.referenced,
    )


@router.post(
    "/projects/{project_id}/config-branch",
    response_model=ConfigBranchOut,
    status_code=status.HTTP_201_CREATED,
)
@needs(Permission.PROJECTS_MANAGE)
async def create_config_branch(
    project_id: int,
    session: SessionDep,
    seed: ConfigBranchSeederDep,
    payload: ConfigBranchIn | None = None,
) -> ConfigBranchOut:
    """Create the `factorial` branch config is read from, empty but for a README. Templates and
    the editor fill it; the default branch's config is never copied.

    The event is what lets the sync guard accept this commit, which no pull request produced. It
    is committed before the ref exists: an event naming a sha no branch points at is harmless,
    and a branch no event names could never be synced.
    """
    project = await _require_project(session, project_id)
    if seed is None:
        row = (
            await session.execute(select(TicketSource).where(TicketSource.project_id == project.id))
        ).scalar_one_or_none()
        detail = (
            f"{display_of(project, row.kind if row is not None else None).unconfigured} "
            "The config branch cannot be seeded."
        )
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)

    async def record(sha: str) -> None:
        await append(
            session,
            type=EventType.CONFIG_BRANCH_CREATED,
            project_id=project.id,
            branch=CONFIG_BRANCH,
            sha=sha,
        )
        await session.commit()

    try:
        sha = await seed(project.github_repo, record)
    except ConfigBranchExists as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=as_sentence(str(exc))
        ) from exc
    except GitLabError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"GitLab refused to create the {CONFIG_BRANCH} branch: " + as_sentence(str(exc)),
        ) from exc
    return ConfigBranchOut(branch=CONFIG_BRANCH, sha=sha)


@router.post("/projects/{project_id}/config-preview", response_model=ConfigPreviewOut)
@needs(Permission.PROJECTS_READ)
async def preview_config_bundle(
    project_id: int, payload: ConfigPreviewIn, session: SessionDep, source: ConfigSourceDep
) -> ConfigPreviewOut:
    """What a commit of this draft would create under `.factorial/`. Writes nothing.

    Reads the repo, because "already present" is the outcome that must never be guessed at: an
    agent the operator has already written prompts for is one this must not offer to overwrite.
    The operator's per-file selection is collected from this response and sent back to
    `config-commits`.
    """
    project = await _require_project(session, project_id)
    forge = await project_forge(session, project)
    proposal = await config_service.preview_config(source, project, payload.content, forge=forge)
    return ConfigPreviewOut(
        files=[_file_out(f) for f in proposal.files.values()],
        components=[_component_out(c) for c in proposal.components],
    )


@router.get(
    "/projects/{project_id}/config-branch/files/{path:path}", response_model=ConfigFileContentOut
)
@needs(Permission.PROJECTS_READ)
async def read_config_branch_file(
    project_id: int, path: str, session: SessionDep, source: ConfigSourceDep
) -> ConfigFileContentOut:
    """One config file's text at the `factorial` head. A sync refusal has no pinned version to
    read from, and a change made from it must start from the head it commits on."""
    project = await _require_project(session, project_id)
    read = await config_service.read_config(session, source, project, process=None, path=path)
    assert read.file is not None
    return ConfigFileContentOut(
        path=read.file.path,
        content=read.file.content,
        head_sha=read.file.head_sha,
        blob_sha=read.file.blob_sha,
    )


@router.get("/projects/{project_id}/config-branch/unknown-head", response_model=UnknownHeadOut)
@needs(Permission.PROJECTS_READ)
async def preview_unknown_head(
    project_id: int, session: SessionDep, source: ConfigSourceDep
) -> UnknownHeadOut:
    """The commits and files between the newest commit the sync guard accepts and the
    `factorial` head, which it does not. Writes nothing; 409 when the head is already known."""
    project = await _require_project(session, project_id)
    head = await adoption.preview_unknown_head(session, source, project)
    files = head.comparison.files
    return UnknownHeadOut(
        head_sha=head.head_sha,
        known_base=head.known_base,
        commits=[ComparedCommitOut(**asdict(c)) for c in head.comparison.commits],
        files=[ComparedFileOut(**asdict(f)) for f in files],
        total_commits=head.comparison.total_commits,
        files_truncated=len(files) >= 300,
        compare_url=head.compare_url,
    )


@router.post(
    "/projects/{project_id}/config-branch/adoptions",
    response_model=ConfigAdoptionOut,
    status_code=status.HTTP_201_CREATED,
)
@needs(Permission.PROJECTS_MANAGE)
async def adopt_config_head(
    project_id: int,
    payload: ConfigAdoptionIn,
    request: Request,
    session: SessionDep,
    source: ConfigSourceDep,
    settings: SettingsDep,
    person: PersonDep,
) -> ConfigAdoptionOut:
    """Vouch for the `factorial` head the person reviewed, then sync it (design.md §7.7).

    A signed-in person from the dashboard only: the cookie rides along from any page, so the
    `Origin` must name the dashboard, and the shared bearer names no one.
    """
    require_dashboard_origin(request, settings, "Adopt a commit from the dashboard.")
    if person is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Sign in to the dashboard to adopt a commit."
        )
    project = await _require_project(session, project_id)
    adopted = await adoption.adopt_head(
        session, source, project, sha=payload.sha, actor=Actor.dashboard(person)
    )
    return ConfigAdoptionOut(
        sha=adopted.sha,
        adopted=adopted.adopted,
        sync=None if adopted.sync is None else _sync_out(adopted.sync),
        sync_error=adopted.sync_error,
    )


@router.post(
    "/projects/{project_id}/config-commits",
    response_model=ConfigCommitOut,
    status_code=status.HTTP_201_CREATED,
)
@needs(Permission.PROJECTS_MANAGE)
async def commit_config(
    project_id: int,
    payload: ConfigCommitIn,
    session: SessionDep,
    source: ConfigSourceDep,
    write_commit: ConfigCommitWriterDep,
    principal: PrincipalDep,
) -> ConfigCommitOut:
    """Commit the config and its agent gaps to `factorial` as the App, then sync that commit.

    The operator's click is the adoption (design.md §7.7): every picked file must be a member of
    the proposal the server recomputes here (tech-stack decision 33), and every edited one a
    member of the branch's own listing at the head read here. A file already in the repo is
    rewritten only as the operator's edit of the branch's own copy, never from the catalog, so
    re-running the builder cannot overwrite a prompt a human edited. The event naming the commit
    is what lets the sync guard take it.
    """
    project = await _require_project(session, project_id)
    result = await config_service.commit_config(
        session,
        source,
        await _config_writer(session, project, write_commit),
        project,
        _draft_of(payload),
        actor=Actor.dashboard(principal),
        message=None,
        expected_head=payload.expected_head,
    )
    return _commit_out(result)


async def _config_writer(
    session: SessionDep, project: Project, write_commit: ConfigCommitWriter | None
) -> ConfigCommitWriter:
    """The forge that receives a config commit, or the 503 saying the project has none."""
    if write_commit is not None:
        return write_commit
    row = (
        await session.execute(select(TicketSource).where(TicketSource.project_id == project.id))
    ).scalar_one_or_none()
    detail = (
        f"{display_of(project, row.kind if row is not None else None).unconfigured} "
        "Commit the config by hand, or connect the project."
    )
    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def _commit_out(result: ConfigCommitResult) -> ConfigCommitOut:
    return ConfigCommitOut(
        sha=result.sha,
        url=result.url,
        branch=CONFIG_BRANCH,
        committed=result.committed,
        components=[_component_out(c) for c in result.components],
        written=result.written,
        deleted=result.deleted,
        sync=None if result.sync is None else _sync_out(result.sync),
        sync_error=result.sync_error,
    )


@router.get(
    "/projects/{project_id}/process-versions/{version_id}/restore",
    response_model=RestorePreviewOut,
)
@needs(Permission.PROJECTS_MANAGE)
async def preview_config_restore(
    project_id: int, version_id: int, session: SessionDep, source: ConfigSourceDep
) -> RestorePreviewOut:
    """What restoring the config folder to this version would write and delete. Writes
    nothing; 409 when the branch head is one no one vouches for."""
    project = await _require_project(session, project_id)
    plan = await config_service.plan_restore(session, source, project, version_id)
    return RestorePreviewOut(
        target_sha=plan.target_sha,
        head_sha=plan.head_sha,
        writes=plan.writes,
        deletes=plan.deletes,
        retires=plan.retires,
        unchanged=plan.unchanged,
    )


@router.post(
    "/projects/{project_id}/config-restores",
    response_model=ConfigCommitOut,
    status_code=status.HTTP_201_CREATED,
)
@needs(Permission.PROJECTS_MANAGE)
async def restore_config_version(
    project_id: int,
    payload: ConfigRestoreIn,
    session: SessionDep,
    source: ConfigSourceDep,
    write_commit: ConfigCommitWriterDep,
    principal: PrincipalDep,
) -> ConfigCommitOut:
    """Commit the config folder back to a synced version's, as the App, then sync that commit
    (tech-stack decision 93). The operator's click is the approval, as it is for a commit."""
    project = await _require_project(session, project_id)
    result = await config_service.restore_config(
        session,
        source,
        await _config_writer(session, project, write_commit),
        project,
        payload.version_id,
        actor=Actor.dashboard(principal),
        expected_head=payload.expected_head,
    )
    return _commit_out(result)


@router.post("/projects/{project_id}/config-checks", response_model=DraftCheckOut)
@needs(Permission.PROJECTS_MANAGE)
async def check_config_draft(
    project_id: int, payload: ConfigCommitIn, session: SessionDep, source: ConfigSourceDep
) -> DraftCheckOut:
    """Exactly the checks `config-commits` runs on this draft, as a verdict. Writes nothing.

    Always 200 with a verdict when the draft could be judged: a config problem is this
    endpoint's result. A forge that cannot be read is still a request error.
    """
    project = await _require_project(session, project_id)
    check = await config_service.check_config(
        session, source, project, _draft_of(payload), surface="dashboard"
    )
    return DraftCheckOut(
        valid=check.valid,
        problems=[out for problem in check.problems for out in _problem_out(problem)],
        warnings=_located_warnings(payload.content, check.warnings),
        would_write=[write.path for write in check.would_write],
        would_delete=check.would_delete,
    )


def _problem_out(problem: ConfigProblem) -> list[DraftProblemOut]:
    """One row per problem the parser found, each with its lines; a refusal it did not split
    stays one row."""
    if not problem.issues:
        return [DraftProblemOut(path=problem.path, message=problem.message, hint=problem.hint)]
    return [
        DraftProblemOut(
            path=problem.path,
            message=issue.message,
            hint=problem.hint,
            where=issue.where,
            line=issue.line,
            end_line=issue.end_line,
        )
        for issue in problem.issues
    ]


def _draft_of(payload: ConfigCommitIn) -> ConfigDraft:
    return ConfigDraft(
        content=payload.content,
        files=[NewFile(item.path, item.body) for item in payload.files],
        edits=[FileEdit(e.path, e.body, e.base_sha) for e in payload.edits],
        created={item.path: item.body for item in payload.created},
        deleted=[FileDelete(d.path, d.base_sha) for d in payload.deleted],
    )


@router.get("/process-templates", response_model=ProcessTemplatesOut)
@needs(SIGNED_IN)
async def process_templates() -> ProcessTemplatesOut:
    """The curated starting points, each a folder of whole process files — one per lane — with
    each lane's parse and its catalog agents for the gallery's preview."""
    out: list[ProcessTemplateOut] = []
    for template in PROCESS_TEMPLATES:
        lanes: list[TemplateLaneOut] = []
        for lane in template.lanes:
            config = parse_named_process(
                lane.text, key=lane.key, origin=f"template {template.key}/{lane.key}"
            )
            lanes.append(
                TemplateLaneOut(
                    key=lane.key,
                    yaml=lane.text,
                    content=config.model_dump(mode="json", by_alias=True),
                    agents=[_agent_detail(agent) for agent in catalog_agents(config)],
                )
            )
        out.append(
            ProcessTemplateOut(
                key=template.key,
                title=template.title,
                description=template.description,
                lanes=lanes,
            )
        )
    return ProcessTemplatesOut(
        templates=out, shells={kind: dict(files) for kind, files in CONFIG_SHELLS.items()}
    )


@router.get("/github-permissions", response_model=list[GitHubPermissionOut])
@needs(SIGNED_IN)
async def github_permissions() -> list[GitHubPermissionOut]:
    """What a project's GitHub App or token must grant: the profile every mint requests. No
    project is needed, so Create project can show it before one exists."""
    return [
        GitHubPermissionOut(scope=scope, access=str(access))
        for scope, access in APP_PERMISSIONS.items()
    ]


@router.get("/vocabulary", response_model=VocabularyOut)
@needs(SIGNED_IN)
async def vocabulary() -> VocabularyOut:
    """The closed registries, for builder pickers."""
    return config_vocabulary()
