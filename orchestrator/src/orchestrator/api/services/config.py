"""Config read, validate, commit and sync: the path behind the builder's Commit and sync, shared
by the dashboard routes and the MCP config tools (design.md §7.7, §7.17).

`_prepare` is the one gate every surface passes, so a validate answers exactly what a commit
would. On every surface but the dashboard (the MCP server, and the assistant's approved
proposals) it also refuses any new file outside `agents/` and `skills/`, any deletion, and any
change to who approves a gate (`_refuse_approver_changes`). Those stay behind a person. Both
surfaces may write agent and skill files; a commit that drops an agent's prohibition sentence is
warned, not refused (tech-stack decision 107).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import yaml
from githubkit.exception import RequestFailed
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.display import HostDisplay
from orchestrator.adapters.registry import project_display
from orchestrator.api.deps import ConfigCommitWriter
from orchestrator.api.readiness import (
    default_or_note,
    parse_snapshot,
    reset_command,
    unknown_head_detail,
)
from orchestrator.api.services.actor import Actor
from orchestrator.api.services.errors import (
    Conflict,
    Invalid,
    NotFound,
    UpstreamFailed,
    as_sentence,
    render,
)
from orchestrator.config import (
    KNOWN_PLACEHOLDERS,
    ConfigError,
    GateStep,
    ProcessConfig,
    TemplateError,
    check_process_key,
    expand_principals,
    parse_process,
)
from orchestrator.config.lint import LintWarning, lint_process
from orchestrator.config.loader import (
    AGENT_FILE,
    AGENTS_DIR,
    MCP_JSON_FILE,
    PROCESS_FILE,
    PROCESS_PREFIX,
    PROCESS_SUFFIX,
    PROCESSES_DIR,
    SKILLS_DIR,
    legacy_mcp_note,
)
from orchestrator.config.locate import LocatedIssue, locate_issues
from orchestrator.config.scaffold import ScaffoldBundle
from orchestrator.config.scaffold.assemble import (
    CONFIG_DIR,
    EditConflict,
    FileDelete,
    FileEdit,
    SelectionError,
    assemble,
    process_bundle_path,
)
from orchestrator.config.scaffold.catalog import Forge
from orchestrator.config.scaffold.propose import ComponentProposal, Proposal, propose
from orchestrator.config.scaffold.validate import validate_bundle
from orchestrator.db.models import ProcessVersion, Project
from orchestrator.events import EventType, append
from orchestrator.events.types import RequestedVia
from orchestrator.factorial import (
    CONFIG_BRANCH,
    ConfigCommitRefused,
    ProcessVersionExists,
    RepoConfigSource,
    register_process_versions,
)
from orchestrator.factorial.inventory import ConfigInventory, classify, config_inventory
from orchestrator.factorial.probe import AgentResolution, agent_gaps, resolve_agents
from orchestrator.factorial.registry import (
    ProcessSyncResult,
    RuntimeBindingInvalid,
    check_folder_runtime_bindings,
    check_runtime_binding,
    check_runtime_bindings,
    is_known_commit,
    known_base,
    latest_process_versions,
)
from orchestrator.forge.config_branch import ConfigBranchMoved
from orchestrator.forge.contents import ContentsNotFound, TreeEntry, TreeTruncated
from orchestrator.github.errors import refusal_reason
from orchestrator.gitlab.client import GitLabError

__all__ = [
    "ConfigCheck",
    "ConfigCommitResult",
    "ConfigDraft",
    "ConfigProblem",
    "ConfigRead",
    "FileText",
    "LaneConfig",
    "LaneRef",
    "NewFile",
    "PlannedWrite",
    "RestorePlan",
    "Surface",
    "SyncedConfig",
    "branch_head",
    "check_config",
    "commit_config",
    "git_blob_sha",
    "plan_restore",
    "preview_config",
    "read_config",
    "restore_config",
    "sync_config",
]

log = logging.getLogger(__name__)

#: Every surface but "dashboard" is guarded.
Surface = Literal["dashboard", "mcp", "chat"]

WriteOrigin = Literal["process", "file", "edit", "stub"]

_AGENTS_PREFIX = f"{CONFIG_DIR}/{AGENTS_DIR}/"
_SKILLS_PREFIX = f"{CONFIG_DIR}/{SKILLS_DIR}/"
_AGENT_PATHS = (_AGENTS_PREFIX, _SKILLS_PREFIX)

#: The sentence that is the only control on what an agent may do (design.md §7.1, §7.17).
PROHIBITION: Final = "never merge, self-approve, add labels, or push to main"
#: One mark per clause, matched as the shipped prompts word them: "approve" or "self-approve",
#: and "push to" any branch, since a prompt names `main`, `develop` or `__BASE_BRANCH__`.
_PROHIBITION_MARKS: Final = tuple(
    re.compile(mark, re.IGNORECASE) for mark in (r"merge", r"approve", r"label", r"push\s+to\b")
)


@dataclass(frozen=True, slots=True)
class _SurfacePolicy:
    #: Dashboard-only checks (approvers, deletions, new files) are skipped.
    trusted: bool
    #: A commit warns when an agent file drops the prohibition sentence (tech-stack decision 107).
    warns_on_prohibition: bool


#: Every surface may write agents and skills; an MCP client's commits pass no human diff,
#: an accepted cost (tech-stack decision 107).
_POLICIES: Final[Mapping[Surface, _SurfacePolicy]] = {
    "dashboard": _SurfacePolicy(trusted=True, warns_on_prohibition=False),
    "mcp": _SurfacePolicy(trusted=False, warns_on_prohibition=True),
    "chat": _SurfacePolicy(trusted=False, warns_on_prohibition=True),
}

#: Every placeholder kept as written, so expanding an approver list resolves its roles and
#: nothing else.
_AS_WRITTEN = {name: f"{{{name}}}" for name in KNOWN_PLACEHOLDERS}


@dataclass(frozen=True, slots=True)
class NewFile:
    """A file from the proposal. `body=None` takes the catalog's own body."""

    path: str
    body: str | None = None


@dataclass(frozen=True, slots=True)
class ConfigDraft:
    content: str
    files: list[NewFile] = field(default_factory=list)
    edits: list[FileEdit] = field(default_factory=list)
    #: Files the operator created, by path. Dashboard-only, like the agent files.
    created: dict[str, str] = field(default_factory=dict)
    #: Files the operator removed. Dashboard-only.
    deleted: list[FileDelete] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PlannedWrite:
    path: str
    origin: WriteOrigin


@dataclass(frozen=True, slots=True)
class ConfigProblem:
    message: str
    #: The config file the problem is in, when it is in one.
    path: str | None = None
    hint: str | None = None
    #: `message` split into the parser's problems, each with its lines in the file, when the
    #: draft holds the text it was read from.
    issues: tuple[LocatedIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ConfigCheck:
    """`valid` means a commit of this draft would be made. `errors` are the parser's; `blockers`
    are the refusals a commit would answer with. `problems` is both, each with its file, for a
    reader that opens the file."""

    valid: bool
    errors: list[str] = field(default_factory=list)
    problems: list[ConfigProblem] = field(default_factory=list)
    warnings: list[LintWarning] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    base_sha: str | None = None
    would_write: list[PlannedWrite] = field(default_factory=list)
    would_delete: list[str] = field(default_factory=list)
    offered: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SyncedConfig:
    result: ProcessSyncResult
    #: One line per referenced agent that does not resolve at the synced sha.
    agent_warnings: list[str]


@dataclass(frozen=True, slots=True)
class ConfigCommitResult:
    sha: str
    url: str
    #: False when the head already held every file: nothing was committed, the head was synced.
    committed: bool
    components: tuple[ComponentProposal, ...]
    written: list[str]
    sync: SyncedConfig | None
    sync_error: str | None
    deleted: list[str] = field(default_factory=list)
    #: Agent files that said the prohibition sentence before this commit and do not after.
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class LaneRef:
    process: str
    version_id: int
    sha: str
    is_default: bool


@dataclass(frozen=True, slots=True)
class LaneConfig:
    row: ProcessVersion
    yaml: str
    inventory: ConfigInventory
    agents: list[AgentResolution]


@dataclass(frozen=True, slots=True)
class FileText:
    path: str
    content: str
    blob_sha: str
    head_sha: str


@dataclass(frozen=True, slots=True)
class ConfigRead:
    lanes: list[LaneRef]
    lane: LaneConfig | None = None
    file: FileText | None = None


@dataclass(frozen=True, slots=True)
class _Prepared:
    config: ProcessConfig
    base_sha: str
    proposal: Proposal
    bundle: ScaffoldBundle
    blobs: Mapping[str, str]
    host: HostDisplay


def git_blob_sha(text: str) -> str:
    """The sha git gives a blob holding `text`, as a tree listing reports it."""
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _parse_draft(content: str, project: Project) -> ProcessConfig:
    try:
        return parse_process(content, origin=f"project {project.id} config-commit")
    except ConfigError as exc:
        raise Invalid(exc.detail) from exc


async def branch_head(source: RepoConfigSource, project: Project) -> str:
    """The config branch's head, or a refusal saying where to create it."""
    try:
        return await source.resolve_ref(project.github_repo, None)
    except ContentsNotFound as exc:
        raise Conflict(str(exc)) from exc


async def _propose_at(
    source: RepoConfigSource, project: Project, config: ProcessConfig, sha: str, *, forge: Forge
) -> Proposal:
    """Preview and commit must offer the same proposal: commit's membership check (§7.7, decision
    33) recomputes what preview showed. So both take `forge` from the project's host."""
    repo = project.github_repo
    agents, skills, mcp = await asyncio.gather(
        source.agent_names(repo, sha),
        source.shared_skill_names(repo, sha),
        source.mcp_server_names(repo, sha),
    )
    return propose(
        config, forge=forge, present_agents=agents, present_skills=skills, present_mcp=mcp
    )


async def preview_config(
    source: RepoConfigSource, project: Project, content: str, *, forge: Forge
) -> Proposal:
    """What a commit of `content` would create, read against the branch head. Writes nothing."""
    config = _parse_draft(content, project)
    head = await branch_head(source, project)
    return await _propose_at(source, project, config, head, forge=forge)


async def _refuse_legacy_layout(source: RepoConfigSource, project: Project, base_sha: str) -> None:
    """Refuse any edit to a repo still carrying the root `.factorial/process.yaml`.

    Sync no longer reads that file, so an edit beside it would leave a process the operator
    believes is live sitting unread. Migration is one `git mv` the operator makes
    deliberately; there is no automatic move and no button that makes one.

    Checked against the ACTUAL base commit. The bundle validator works in a temp directory
    holding only the submitted files, so it cannot see the repo file this would collide with.
    """
    root = await source.resolve_dir(project.github_repo, base_sha)
    legacy = f"{root}/{PROCESS_FILE}"
    try:
        await source.read_file(project.github_repo, legacy, base_sha)
    except ContentsNotFound:
        return
    raise Conflict(
        f"{project.github_repo} still keeps its process at {legacy}, which Factorial no "
        f"longer reads. The editor writes {root}/{PROCESSES_DIR}/"
        f"{PROCESS_PREFIX}<name>{PROCESS_SUFFIX}. Move it first:\n"
        f"  git mv {legacy} {root}/{PROCESSES_DIR}/"
        f"{PROCESS_PREFIX}<name>{PROCESS_SUFFIX}\n"
        "Here <name> is the file's own `name:` field."
    )


def _parsed_by_loader(path: str) -> bool:
    """Whether `load_config_folder` reads this listed file's content, not only its existence."""
    parts = path.split("/")[1:]
    match len(parts):
        case 1:
            return parts[0] in (PROCESS_FILE, MCP_JSON_FILE)
        case 2:
            folder, name = parts
            return (
                folder == PROCESSES_DIR
                and name.startswith(PROCESS_PREFIX)
                and name.endswith(PROCESS_SUFFIX)
            )
        case 3:
            return parts[0] == AGENTS_DIR and parts[2] == AGENT_FILE
        case _:
            return False


async def _read_files(
    source: RepoConfigSource, repo: str, sha: str, listing: Sequence[TreeEntry]
) -> dict[str, str]:
    """The folder an edit commit is validated against, at `sha`.

    Only the files the loader parses are read; every other path stands as an empty file, since
    the loader only checks that prompts and `SKILL.md` exist. Reading them all would refuse every
    edit on a repo holding one binary or over-large file the loader never opens.
    """

    async def read(path: str) -> str:
        if not _parsed_by_loader(path):
            return ""
        try:
            return await source.read_file(repo, path, sha)
        except ValueError as exc:  # not UTF-8, or over the contents API's size limit
            raise Invalid(
                "The file cannot be read as text, so the config cannot be checked: "
                f"{as_sentence(str(exc))}",
                path=path,
            ) from exc

    try:
        texts = await asyncio.gather(*(read(entry.path) for entry in listing))
    except ContentsNotFound as exc:
        raise UpstreamFailed(f"{as_sentence(str(exc))} Try again.") from exc
    return {entry.path: text for entry, text in zip(listing, texts, strict=True)}


def _approver_view(config: ProcessConfig) -> dict[str, tuple[tuple[str, ...], str | None]]:
    """Each gate's approvers, roles expanded so a change to a role's members shows here too."""
    view: dict[str, tuple[tuple[str, ...], str | None]] = {}
    for step in config.steps:
        if not isinstance(step, GateStep):
            continue
        try:
            approvers = expand_principals(step.gate.approvers, config.roles, _AS_WRITTEN)
        except TemplateError:
            approvers = step.gate.approvers
        view[step.name] = (tuple(sorted(approvers)), step.gate.approver_permission)
    return view


async def _base_approvers(
    source: RepoConfigSource, repo: str, path: str, base_sha: str
) -> dict[str, tuple[tuple[str, ...], str | None]]:
    try:
        text = await source.read_file(repo, path, base_sha)
    except ContentsNotFound as exc:
        raise UpstreamFailed(
            f"Factorial couldn't read {path} from the repository. Try again."
        ) from exc
    try:
        return _approver_view(parse_process(text, origin=f"{repo}:{path}@{base_sha[:7]}"))
    except ConfigError as exc:
        raise Invalid(
            f"{path} does not parse on the {CONFIG_BRANCH} branch, so a change to its gate "
            "approvers cannot be ruled out. Make this change from the dashboard."
        ) from exc


async def _refuse_approver_changes(
    source: RepoConfigSource, repo: str, prepared: _Prepared
) -> None:
    """On a lane the branch has, adding, removing or renaming a gate is an approver change, as is
    a change to a gate's `approvers` or `approverPermission`. A lane the branch lacks may add
    gates only with both left unset: no approvers and no `approverPermission`."""
    for path in sorted(prepared.bundle.files):
        if classify(path, root=CONFIG_DIR) != "process":
            continue
        try:
            config = parse_process(prepared.bundle.files[path], origin=path)
        except ConfigError as exc:
            raise Invalid(exc.detail) from exc
        if path in prepared.blobs:
            before = await _base_approvers(source, repo, path, prepared.base_sha)
            after = _approver_view(config)
            changed = [g for g in sorted(set(before) | set(after)) if before.get(g) != after.get(g)]
            if changed:
                raise Invalid(
                    f"{path}: gate {changed[0]!r} is added, removed or renamed, or changes "
                    "`approvers` or `approverPermission`. That change is dashboard-only, "
                    "because a person decides who approves.",
                    tool_hint="Keep every gate, and its approver fields, as "
                    "factorial_config_read shows them.",
                )
            continue
        named = sorted(
            step.name
            for step in config.steps
            if isinstance(step, GateStep)
            and (step.gate.approvers or step.gate.approver_permission is not None)
        )
        if named:
            raise Invalid(
                f"{path}: new gate {named[0]!r} sets `approvers` or `approverPermission`. That is "
                "dashboard-only, because a person decides who approves.",
                hint="Leave both unset here and set them from the dashboard.",
            )


_PROPOSAL_MOVED: Final = (
    f"The {CONFIG_BRANCH} branch moved since this was proposed. "
    "Ask the assistant to read it again and propose again."
)
_READ_MOVED: Final = "The file changed since it was read. Try again."


async def _known_head(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    expected_head: str | None,
    *,
    moved: str,
) -> str:
    """The config branch's head, refused when it is not the one the caller saw (`moved` says so),
    or not one this install vouches for."""
    head = await branch_head(source, project)
    if expected_head is not None and head != expected_head:
        raise Conflict(moved)
    # Building on an agent's push would carry it into a commit the event then vouches for.
    if not await is_known_commit(session, source, project, head):
        known = await known_base(session, source, project, head)
        detail = unknown_head_detail(head, known)
        raise Conflict(
            detail if known is None else f"{detail}\n  {reset_command(known)}",
            code="unknown_head",
        )
    return head


async def _prepare(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    draft: ConfigDraft,
    *,
    surface: Surface,
    expected_head: str | None = None,
) -> _Prepared:
    config = _parse_draft(draft.content, project)
    try:
        check_process_key(config.name, f"project {project.id} config-commit")
    except ConfigError as exc:
        raise Invalid(exc.detail) from exc
    policy = _POLICIES[surface]
    if not policy.trusted:
        invented = sorted(
            path
            for path in draft.created
            if not path.startswith(_AGENT_PATHS)
        )
        if invented:
            raise Invalid(
                f"{invented[0]} is a new file, and new files are dashboard-only, "
                "because a person names every path the commit invents.",
                hint="Drop it, and create files from the dashboard's config editor. "
                f"New files under {_AGENTS_PREFIX} and {_SKILLS_PREFIX} may be committed here.",
            )
        if draft.deleted:
            raise Invalid(
                f"{min(d.path for d in draft.deleted)} is a deletion, and deletions are "
                "dashboard-only, because a person decides what leaves the config.",
                hint="Drop it, and delete files from the dashboard's config editor.",
            )

    repo = project.github_repo
    # One sha for every read and the commit's parent: they must never see different states.
    moved = _READ_MOVED if surface == "dashboard" else _PROPOSAL_MOVED
    base_sha = await _known_head(session, source, project, expected_head, moved=moved)
    await _refuse_legacy_layout(source, project, base_sha)
    host = await project_display(session, project)
    forge: Forge = "gitlab" if host.kind == "gitlab" else "github"
    proposal = await _propose_at(source, project, config, base_sha, forge=forge)
    listing = await source.list_files(repo, base_sha)
    blobs = {entry.path: entry.sha for entry in listing}
    selected = {
        f.path: f.body if f.body is not None else _catalog_body(proposal, f.path)
        for f in draft.files
    }
    try:
        bundle = assemble(
            config,
            draft.content,
            selected,
            proposal,
            edits=draft.edits,
            created=draft.created,
            deleted=draft.deleted,
            repo_blobs=blobs,
        )
        # Edits, new files and deletions change the folder beside the lane, so the whole of it
        # is checked.
        whole = bool(draft.edits or draft.created or draft.deleted)
        base_files = await _read_files(source, repo, base_sha, listing) if whole else None
        loaded = validate_bundle(bundle, base_files=base_files)
    except EditConflict as exc:
        raise Conflict(exc.detail) from exc
    except SelectionError as exc:
        raise Invalid(exc.detail) from exc
    except ConfigError as exc:
        in_folder = exc.origin.startswith(f"{CONFIG_DIR}/")
        raise Invalid(exc.detail, path=exc.origin if in_folder else None) from exc
    try:
        if whole:
            await check_folder_runtime_bindings(
                session, project.organization_id, loaded, submitted=config.name
            )
        else:
            await check_runtime_binding(session, project.organization_id, config)
    except RuntimeBindingInvalid as exc:
        raise Invalid(str(exc)) from exc

    prepared = _Prepared(config, base_sha, proposal, bundle, blobs, host)
    if not policy.trusted:
        await _refuse_approver_changes(source, repo, prepared)
    return prepared


def _catalog_body(proposal: Proposal, path: str) -> str:
    proposed = proposal.files.get(path)
    # An unproposed path is `assemble`'s to refuse, by name.
    return proposed.body if proposed is not None else ""


def _planned(prepared: _Prepared, draft: ConfigDraft) -> list[PlannedWrite]:
    edited = {edit.path for edit in draft.edits}
    process_path = process_bundle_path(prepared.config.name)

    def origin(path: str) -> WriteOrigin:
        if path == process_path:
            return "process"
        if path in edited:
            return "edit"
        return "stub" if path in prepared.bundle.stub_paths else "file"

    return [PlannedWrite(path, origin(path)) for path in sorted(prepared.bundle.files)]


def _offered(proposal: Proposal) -> list[str]:
    """The catalog files a draft may add to `files`."""
    return sorted(
        {
            path
            for component in proposal.components
            if not component.present_in_repo
            for offer in component.variants
            if offer.offered
            for path in offer.paths
        }
    )


async def check_config(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    draft: ConfigDraft,
    *,
    surface: Surface,
) -> ConfigCheck:
    """Exactly the checks `commit_config` runs, as a verdict. Bad config never raises; a GitHub
    failure does. A parse error reads nothing from GitHub."""
    try:
        config = _parse_draft(draft.content, project)
    except Invalid as exc:
        problem = ConfigProblem(exc.message, issues=_located(exc, draft.content))
        return ConfigCheck(valid=False, errors=[exc.message], problems=[problem])
    warnings = lint_process(config)
    try:
        prepared = await _prepare(session, source, project, draft, surface=surface)
    except (Conflict, Invalid) as exc:
        located = _located(exc, _draft_text(draft, exc.path)) if exc.path else ()
        return ConfigCheck(
            valid=False,
            warnings=warnings,
            blockers=[render(exc)],
            problems=[ConfigProblem(exc.message, path=exc.path, hint=exc.hint, issues=located)],
        )
    return ConfigCheck(
        valid=True,
        warnings=warnings,
        base_sha=prepared.base_sha,
        would_write=_planned(prepared, draft),
        would_delete=sorted(prepared.bundle.deleted),
        offered=_offered(prepared.proposal),
    )


def _located(exc: Exception, text: str | None) -> tuple[LocatedIssue, ...]:
    """The parser's problems behind a refusal, each with its lines in `text`."""
    cause = exc.__cause__
    if text is None or not isinstance(cause, ConfigError):
        return ()
    return tuple(locate_issues(text, cause.issues))


def _draft_text(draft: ConfigDraft, path: str) -> str | None:
    """The text the draft gives `path`, when it gives one. A file the draft does not carry is
    the branch's, and lines in it would not be the lines on screen."""
    if path in draft.created:
        return draft.created[path]
    for edit in draft.edits:
        if edit.path == path:
            return edit.body
    for file in draft.files:
        if file.path == path:
            return file.body
    return None


async def _synced(result: ProcessSyncResult, source: RepoConfigSource, repo: str) -> SyncedConfig:
    # The snapshots are written either way. Agents pinned by convention may still be missing or
    # unparseable, and that has always surfaced at the first spawn instead of here. Reported once
    # for the whole call: several lanes usually share agents, and one gap named three times reads
    # as three gaps.
    warnings: dict[str, None] = {}
    for entry in result.results:
        config, _ = parse_snapshot(entry.row)
        if config is None:
            continue
        for gap in await agent_gaps(source, repo, result.sha, config):
            warnings[gap.line()] = None
    try:
        note = legacy_mcp_note(await source.legacy_mcp_paths(repo, result.sha))
    except TreeTruncated:
        note = None
    if note:
        warnings[note] = None
    return SyncedConfig(result=result, agent_warnings=sorted(warnings))


async def sync_config(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    *,
    ref: str | None = None,
    sha: str | None = None,
) -> SyncedConfig:
    """`register_process_versions`, with its refusals as service errors. Nothing is written when
    it refuses."""
    try:
        result = await register_process_versions(session, source, project, ref=ref, sha=sha)
    except ProcessVersionExists as exc:
        raise Conflict(as_sentence(str(exc))) from exc
    except ContentsNotFound as exc:
        # A missing ref or a repo with no `.factorial/` is an operator problem with a fixable
        # cause, so it must not surface as the generic 500 handler's "internal error".
        raise Invalid(
            f"Factorial couldn't read the config from {project.github_repo}: "
            f"{as_sentence(str(exc))}"
        ) from exc
    except ConfigError as exc:
        raise Invalid(f"Factorial couldn't sync the config at {exc.origin}. {exc.detail}") from exc
    except ConfigCommitRefused as exc:
        # Refused before anything was written: the sync guard.
        raise Invalid(as_sentence(str(exc)), code="unknown_head") from exc
    except RuntimeBindingInvalid as exc:
        # Refused before anything was written: a `runtime:` the registry does not define, or
        # a process that names none.
        raise Invalid(
            as_sentence(str(exc)),
            code="runtime_missing" if exc.missing else None,
            missing_runtimes=exc.missing,
        ) from exc
    except GitLabError as exc:
        raise Invalid(
            f"Factorial couldn't read the config from {project.github_repo}: "
            f"{as_sentence(str(exc))}"
        ) from exc
    return await _synced(result, source, project.github_repo)


_SURFACES: Final[Mapping[RequestedVia, Surface]] = {
    RequestedVia.DASHBOARD: "dashboard",
    RequestedVia.MCP: "mcp",
    RequestedVia.CHAT: "chat",
}
_THROUGH: Final[Mapping[RequestedVia, str]] = {
    RequestedVia.MCP: "the Factorial MCP server",
    RequestedVia.CHAT: "the Factorial assistant",
}


def _commit_message(
    process: str, actor: Actor, message: str | None, *, retiring: bool = False
) -> str:
    if actor.via is RequestedVia.DASHBOARD:
        verb = "Delete" if retiring else "Update"
        return f"{verb} the {process} process from the Factorial dashboard"
    through = _THROUGH[actor.via]
    if subject := " ".join((message or "").split()):
        return f"{subject}\n\nRequested by {actor.by} through {through}"
    return f"Update the {process} process through {through}\n\nRequested by {actor.by}"


async def _write_and_sync(
    session: AsyncSession,
    source: RepoConfigSource,
    writer: ConfigCommitWriter,
    project: Project,
    base_sha: str,
    files: Mapping[str, str | None],
    message: str,
    details: Mapping[str, Any],
) -> tuple[str, SyncedConfig | None, str | None]:
    """One commit on `base_sha`, its event written before the ref moves (decision 53), then the
    sync of exactly that commit. Returns the sha, the sync, and why the sync failed when it did:
    the commit has landed by then, so that is an answer and not a refusal."""
    repo = project.github_repo

    async def record(sha: str) -> None:
        await append(
            session,
            type=EventType.CONFIG_COMMITTED,
            project_id=project.id,
            branch=CONFIG_BRANCH,
            sha=sha,
            **details,
        )
        await session.commit()

    try:
        sha = await writer(repo, CONFIG_BRANCH, base_sha, files, message, record)
    except ConfigBranchMoved as exc:
        raise Conflict(f"The {CONFIG_BRANCH} branch moved during the commit. Try again.") from exc
    except RequestFailed as exc:
        raise Conflict(
            f"GitHub refused the config commit: {as_sentence(refusal_reason(exc))}"
        ) from exc
    except GitLabError as exc:
        raise Conflict(f"GitLab refused the config commit: {as_sentence(str(exc))}") from exc

    try:
        # A savepoint, so a failed sync leaves nothing half-written beside the committed event.
        async with session.begin_nested():
            result = await register_process_versions(session, source, project, sha=sha)
        return sha, await _synced(result, source, repo), None
    except Exception as exc:  # the commit landed; the operator can press Sync once it is fixed
        log.warning("config commit %s on %s did not sync: %s", sha[:7], repo, exc)
        return sha, None, exc.detail if isinstance(exc, ConfigError) else str(exc) or repr(exc)


async def commit_config(
    session: AsyncSession,
    source: RepoConfigSource,
    writer: ConfigCommitWriter,
    project: Project,
    draft: ConfigDraft,
    *,
    actor: Actor,
    message: str | None,
    expected_head: str | None = None,
) -> ConfigCommitResult:
    """Commit the draft and its agent gaps to `factorial` as the App, then sync that commit.

    Every picked file must be a member of the proposal recomputed here (tech-stack decision 33),
    and every edited one a member of the branch's own listing at the head read here. The event
    naming the commit is what lets the sync guard take it, so it is committed before the ref
    moves (decision 53). A draft the head already holds commits nothing and re-syncs the head,
    which is what makes a retried commit safe. `expected_head` is the head an approved
    proposal's diff was drawn against: a branch that has moved since refuses the commit.
    """
    prepared = await _prepare(
        session,
        source,
        project,
        draft,
        surface=_SURFACES[actor.via],
        expected_head=expected_head,
    )
    repo = project.github_repo
    config, bundle, host = prepared.config, prepared.bundle, prepared.host
    removed = sorted(bundle.deleted)
    held = all(
        prepared.blobs.get(path) == git_blob_sha(text) for path, text in bundle.files.items()
    )
    if held and not removed:
        synced = await sync_config(session, source, project, sha=prepared.base_sha)
        return ConfigCommitResult(
            sha=prepared.base_sha,
            url=host.commit_href(repo, prepared.base_sha),
            committed=False,
            components=prepared.proposal.components,
            written=[],
            sync=synced,
            sync_error=None,
        )

    warnings = (
        await _dropped_prohibition(source, repo, prepared)
        if _POLICIES[_SURFACES[actor.via]].warns_on_prohibition
        else []
    )
    sha, sync, sync_error = await _write_and_sync(
        session,
        source,
        writer,
        project,
        prepared.base_sha,
        {**bundle.files, **dict.fromkeys(removed)},
        _commit_message(
            config.name,
            actor,
            message,
            retiring=process_bundle_path(config.name) in bundle.deleted,
        ),
        {
            "process": config.name,
            **({"deleted": removed} if removed else {}),
            **actor.fields(),
        },
    )
    return ConfigCommitResult(
        sha=sha,
        url=host.commit_href(repo, sha),
        committed=True,
        components=prepared.proposal.components,
        written=sorted(bundle.files),
        sync=sync,
        sync_error=sync_error,
        deleted=removed,
        warnings=warnings,
    )


def _says_prohibition(text: str) -> bool:
    return all(mark.search(text) for mark in _PROHIBITION_MARKS)


async def _dropped_prohibition(
    source: RepoConfigSource, repo: str, prepared: _Prepared
) -> list[str]:
    """One line per agent file whose text at the base says the prohibition sentence and whose
    committed text does not, and one per changed or new manifest whose prompts do not say it.
    Warn-only by owner decision (tech-stack decision 107)."""
    files = prepared.bundle.files
    candidates = [
        path
        for path, text in sorted(files.items())
        if path.startswith(_AGENTS_PREFIX)
        and path in prepared.blobs
        and not _says_prohibition(text)
    ]
    bases = await asyncio.gather(
        *(source.read_file(repo, path, prepared.base_sha) for path in candidates)
    )
    dropped = [
        path for path, base in zip(candidates, bases, strict=True) if _says_prohibition(base)
    ]
    warnings = [f"{path} no longer says agents {PROHIBITION}." for path in dropped]
    # A manifest repointed at a new prompt drops the sentence without editing any old file.
    manifests = [
        (path, _prompt_paths(path, text))
        for path, text in sorted(files.items())
        if path.startswith(_AGENTS_PREFIX)
        and path.endswith("/agent.yaml")
        and prepared.blobs.get(path) != git_blob_sha(text)
    ]
    for manifest, prompts in manifests:
        if not prompts or any(p in dropped for p in prompts):
            continue
        texts = await asyncio.gather(*(_text_of(source, repo, prepared, p) for p in prompts))
        if not any(_says_prohibition(text) for text in texts):
            warnings.append(f"{manifest} points at prompts that do not say agents {PROHIBITION}.")
    return warnings


def _prompt_paths(manifest: str, text: str) -> list[str]:
    try:
        prompts = yaml.safe_load(text).get("prompts") or {}
        names = [prompts["system"], prompts["instructions"]]
    except (yaml.YAMLError, AttributeError, KeyError, TypeError):
        return []
    folder = manifest.rsplit("/", 1)[0]
    return [posixpath.normpath(f"{folder}/{name}") for name in names if isinstance(name, str)]


async def _text_of(source: RepoConfigSource, repo: str, prepared: _Prepared, path: str) -> str:
    if path in prepared.bundle.files:
        return prepared.bundle.files[path]
    if path not in prepared.blobs:
        return ""
    return await source.read_file(repo, path, prepared.base_sha)


_HISTORY_MOVED: Final = (
    f"The {CONFIG_BRANCH} branch moved since you opened the history. Open it again."
)


@dataclass(frozen=True, slots=True)
class RestorePlan:
    """What putting the config folder back to a synced version does to the branch head."""

    target_sha: str
    head_sha: str
    #: Paths whose text differs from the head's, or that the head lacks.
    writes: list[str]
    #: Paths the head has and the version does not.
    deletes: list[str]
    #: Processes the head offers and the version does not: the sync retires them.
    retires: list[str]

    @property
    def unchanged(self) -> bool:
        return not self.writes and not self.deletes


async def plan_restore(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    version_id: int,
    *,
    expected_head: str | None = None,
) -> RestorePlan:
    """The difference between a synced version's folder and the branch head. Writes nothing.

    The caller names a version row and nothing else: the commit, and every path read, come from
    that row and from the two listings read here.
    """
    repo = project.github_repo
    row = await session.get(ProcessVersion, version_id)
    if row is None or row.project_id != project.id or row.source_repo != repo:
        raise NotFound(f"{project.name} has no version {version_id} synced from {repo}.")
    target = row.source_commit_sha
    head = await _known_head(session, source, project, expected_head, moved=_HISTORY_MOVED)
    root, head_root = await asyncio.gather(
        source.resolve_dir(repo, target), source.resolve_dir(repo, head)
    )
    wanted = {entry.path: entry.sha for entry in await source.list_files(repo, target)}
    held = {entry.path: entry.sha for entry in await source.list_files(repo, head)}
    # The root file is read for ever and never written again (decision 37).
    if root != head_root or f"{root}/{PROCESS_FILE}" in wanted:
        raise Invalid(
            "That version keeps its config in a layout the editor no longer writes, so the "
            "dashboard cannot restore it."
        )
    then, now = await asyncio.gather(
        source.process_names(repo, target), source.process_names(repo, head)
    )
    return RestorePlan(
        target_sha=target,
        head_sha=head,
        writes=sorted(path for path, blob in wanted.items() if held.get(path) != blob),
        deletes=sorted(set(held) - set(wanted)),
        retires=sorted(set(now) - set(then)),
    )


async def restore_config(
    session: AsyncSession,
    source: RepoConfigSource,
    writer: ConfigCommitWriter,
    project: Project,
    version_id: int,
    *,
    actor: Actor,
    expected_head: str,
) -> ConfigCommitResult:
    """Commit the config folder back to a synced version's, then sync that commit.

    A commit and not a re-sync of the old one (decision 93): re-syncing leaves the branch ahead
    of what runs, and the next sync brings the changes back. `expected_head` is the head the
    person's preview was drawn against. Everything that can refuse does so before the write.
    """
    plan = await plan_restore(session, source, project, version_id, expected_head=expected_head)
    repo = project.github_repo
    host = await project_display(session, project)
    if plan.unchanged:
        synced = await sync_config(session, source, project, sha=plan.head_sha)
        return ConfigCommitResult(
            sha=plan.head_sha,
            url=host.commit_href(repo, plan.head_sha),
            committed=False,
            components=(),
            written=[],
            sync=synced,
            sync_error=None,
        )
    try:
        await check_runtime_bindings(
            session, project.organization_id, await source.load_processes(repo, plan.target_sha)
        )
    except RuntimeBindingInvalid as exc:
        raise Invalid(as_sentence(str(exc))) from exc
    except ConfigError as exc:
        raise Invalid(f"That version no longer loads. {exc.detail}") from exc

    async def read(path: str) -> str:
        try:
            return await source.read_file(repo, path, plan.target_sha)
        except ValueError as exc:  # not UTF-8, or over the contents API's size limit
            raise Invalid(
                f"The file is not text at {plan.target_sha[:7]}, so the dashboard cannot "
                "restore it.",
                path=path,
            ) from exc
        except ContentsNotFound as exc:
            raise UpstreamFailed(f"{as_sentence(str(exc))} Try again.") from exc

    bodies = await asyncio.gather(*(read(path) for path in plan.writes))
    sha, sync, sync_error = await _write_and_sync(
        session,
        source,
        writer,
        project,
        plan.head_sha,
        {**dict(zip(plan.writes, bodies, strict=True)), **dict.fromkeys(plan.deletes)},
        f"Restore the config to {plan.target_sha[:7]} from the Factorial dashboard",
        {"restored_from": plan.target_sha, **actor.fields()},
    )
    return ConfigCommitResult(
        sha=sha,
        url=host.commit_href(repo, sha),
        committed=True,
        components=(),
        written=plan.writes,
        sync=sync,
        sync_error=sync_error,
        deleted=plan.deletes,
    )


async def _lane_config(
    source: RepoConfigSource, project: Project, row: ProcessVersion
) -> LaneConfig:
    repo, sha = row.source_repo, row.source_commit_sha
    try:
        path = source.process_path(row.process_key)
    except ValueError as exc:
        raise UpstreamFailed(
            "Factorial couldn't read the pinned process file from the repository. Try again."
        ) from exc
    try:
        text = await source.read_process_text(repo, path, sha)
    except (ContentsNotFound, ConfigError) as exc:
        if is_missing(exc):
            raise await pinned_file_missing(source, repo, path, sha) from exc
        raise UpstreamFailed(
            "Factorial couldn't read the pinned process file from the repository. Try again."
        ) from exc
    except (ValueError, RequestFailed, GitLabError) as exc:
        raise UpstreamFailed(
            "Factorial couldn't read the pinned process file from the repository. Try again."
        ) from exc
    config, _ = parse_snapshot(row)
    inventory = await config_inventory(source, repo, pinned_sha=sha, config=config)
    agents = await resolve_agents(source, repo, sha, config) if config is not None else []
    return LaneConfig(row=row, yaml=text, inventory=inventory, agents=agents)


def is_missing(exc: BaseException) -> bool:
    """A read that found no file, as against one that failed: `_read` wraps the miss."""
    return isinstance(exc, ContentsNotFound) or isinstance(exc.__cause__, ContentsNotFound)


async def pinned_file_missing(
    source: RepoConfigSource, repo: str, path: str, sha: str
) -> Conflict:
    """A pinned commit that holds no file at `path` is the repository's state, not an outage:
    retrying cannot help, and a legacy layout there says what to move."""
    legacy = await source.legacy_layout(repo, sha)
    return Conflict(legacy or f"{repo} has no {path} at {sha[:7]}.")


async def _head_file(source: RepoConfigSource, project: Project, path: str) -> FileText:
    """At the head, not at a pin: an edit's `base_sha` must be the blob a commit checks."""
    repo = project.github_repo
    head = await branch_head(source, project)
    listed = {entry.path: entry.sha for entry in await source.list_files(repo, head)}
    # Membership, not a prefix test: a path the caller supplies never decides what is read.
    blob = listed.get(path)
    if blob is None:
        raise NotFound(
            f"{path} is not in the config folder at {head[:7]}.", candidates=sorted(listed)[:20]
        )
    try:
        content = await source.read_file(repo, path, head)
    except ContentsNotFound as exc:
        raise UpstreamFailed(
            f"Factorial couldn't read {path} from the repository. Try again."
        ) from exc
    except ValueError as exc:
        raise Invalid(f"{path} cannot be read as text: {as_sentence(str(exc))}") from exc
    return FileText(path=path, content=content, blob_sha=blob, head_sha=head)


async def read_config(
    session: AsyncSession,
    source: RepoConfigSource,
    project: Project,
    *,
    process: str | None,
    path: str | None,
) -> ConfigRead:
    """The available lanes; with `process`, that lane at its pinned commit; with `path`, one
    config file at the `factorial` head."""
    rows = await latest_process_versions(session, project.id)
    default, _ = default_or_note(project)
    lanes = [
        LaneRef(key, row.id, row.source_commit_sha, key == default) for key, row in rows.items()
    ]
    lane: LaneConfig | None = None
    if process is not None:
        row = rows.get(process)
        if row is None:
            raise NotFound(f"{project.name} has no process {process!r}.", candidates=sorted(rows))
        lane = await _lane_config(source, project, row)
    file = await _head_file(source, project, path) if path is not None else None
    return ConfigRead(lanes=lanes, lane=lane, file=file)
