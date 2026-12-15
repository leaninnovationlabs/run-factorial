from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from orchestrator.adapters.registry import UnknownHost, tracker_entry
from orchestrator.api.schemas.common import _Out
from orchestrator.config.lint import LintWarning
from orchestrator.config.loader import MAX_CONFIG_CHARS
from orchestrator.factorial.runtime_policy import validate_settings, without_stale_notes
from orchestrator.forge.host import github_host
from orchestrator.forge.hosts import MAX_CA_CHARS
from orchestrator.forge.repos import (
    GITHUB_REPO_PATTERN,
    GITLAB_REPO_PATTERN,
    match_repo,
    normalize_repo,
    without_host,
)

__all__ = [
    "AlwaysEgressOut",
    "ComparedCommitOut",
    "ComparedFileOut",
    "ComponentOut",
    "ConfigAdoptionIn",
    "ConfigAdoptionOut",
    "ConfigBranchIn",
    "ConfigBranchOut",
    "ConfigCommitIn",
    "ConfigCommitOut",
    "ConfigEditIn",
    "ConfigFileContentOut",
    "ConfigFileOut",
    "ConfigFilesOut",
    "ConfigPreviewIn",
    "ConfigPreviewOut",
    "DefaultProcessIn",
    "FileProposalOut",
    "ForgeDisplayOut",
    "InviteAccepted",
    "InviteCreated",
    "InviteIn",
    "InviteOut",
    "InvitePreviewOut",
    "LabelSpecOut",
    "LabelsCreated",
    "LabelsListOut",
    "MemberOut",
    "MemberPatch",
    "OrganizationDetail",
    "OrganizationIn",
    "OrganizationSettings",
    "PendingIssueOut",
    "PredicateOut",
    "ProcessSummary",
    "ProcessSyncOut",
    "ProcessSyncResultOut",
    "ProcessTemplateOut",
    "ProcessTemplatesOut",
    "ProcessValidateIn",
    "ProcessValidateOut",
    "ProcessVersionDetailOut",
    "ProcessVersionOut",
    "ProcessVersionRawOut",
    "ProcessVersionSyncIn",
    "ProjectActiveIn",
    "ProjectDetail",
    "ProjectIn",
    "ProjectListItem",
    "ProjectOut",
    "ProjectPatch",
    "ProjectReadiness",
    "ReadinessItem",
    "RoleOut",
    "RuntimeProvidedSecret",
    "SecretList",
    "SecretName",
    "SecretValueIn",
    "TemplateLaneOut",
    "TicketSourceIn",
    "TicketSourceOut",
    "TrackerDisplayOut",
    "TrackerUsersChange",
    "UnknownHeadOut",
    "VariantOfferOut",
    "VocabularyOut",
    "checked_repo",
]


# -------------------------------------------------------------------------------- admin
#
# Ordered so nothing is forward-referenced: `ProjectDetail` embeds a ticket source and a process
# version, so those come first.


def _checked_settings[T: (dict[str, Any], dict[str, Any] | None)](value: T) -> T:
    # Refused at the write: a malformed list would otherwise refuse every E2B spawn later.
    if value is not None:
        validate_settings(value)
        return cast(T, without_stale_notes(value))
    return value


def _gitlab_settings(settings: object) -> bool:
    """The host `create_project` stores: `forge` when given, else GitLab for a GitLab bag."""
    if not isinstance(settings, dict):
        return False
    if "forge" in settings:
        return settings["forge"] == "gitlab"
    bag = settings.get("gitlab")
    return isinstance(bag, dict) and bool(bag)


def checked_repo(value: str, *, gitlab: bool, origin: str = "") -> str:
    """`github_repo` held to its forge's shape: owner/name on GitHub, taken from a URL on the
    project's own GitHub `origin` alone; on GitLab a path of any depth, taken from a URL on any
    host. Raises `ValueError`."""
    if gitlab:
        return match_repo(without_host(value), GITLAB_REPO_PATTERN, label="github_repo")
    parts = urlsplit(origin)
    if parts.hostname and value.startswith((f"{origin}/", f"git@{parts.hostname}:")):
        value = without_host(value)
    return match_repo(value, GITHUB_REPO_PATTERN, label="github_repo")


class TicketSourceIn(BaseModel):
    """What the project reacts to. Separate from `github_repo` because intake and artifacts can
    differ (data-model.md). `kind` is any registered tracker, and that tracker reads
    `external_ref` (`TrackerEntry.normalize_ref`)."""

    kind: str = "github"
    external_ref: str = Field(min_length=1)
    #: The *name* of a `secret` row holding the webhook secret, never the secret itself.
    webhook_secret_ref: str | None = None

    @model_validator(mode="after")
    def _check_external_ref(self) -> TicketSourceIn:
        try:
            entry = tracker_entry(self.kind)
        except UnknownHost:
            raise ValueError(f"Factorial has no tracker named {self.kind}.") from None
        ref = entry.normalize_ref(self.external_ref)
        # Whatever the tracker accepts: an empty reference reads the code repository's issues
        # (`intake_repo`).
        if not ref.strip():
            raise ValueError("A ticket source needs a reference.")
        self.external_ref = ref
        return self


class GitHubConnectionIn(BaseModel):
    """A project's GitHub credentials. A secret left blank keeps the stored one; the secrets
    never come back out (`GitHubConnectionOut`). Mode `factorial` takes none of them: its
    authority is the caller's sign-in to GitHub (`api.services.github_app`). It takes the
    repositories the caller chose, which must be the project's: another member can move those
    until the save."""

    mode: Literal["app", "token", "factorial"]
    app_id: str | None = None
    private_key: SecretStr | None = None
    webhook_secret: SecretStr | None = None
    token: SecretStr | None = None
    #: Found from GitHub when left blank.
    bot_login: str | None = None
    #: A GitHub Enterprise Server origin; empty is github.com, and None keeps the stored one.
    base_url: str | None = None
    #: PEM for a server behind a private CA; empty clears it, and None keeps the stored one
    #: unless the server URL changes.
    ca_bundle: str | None = None
    #: `factorial` only, and required: the code repository the caller chose.
    repository: str | None = None
    #: `factorial` only: where the issues are, null when they are in `repository`.
    intake_repository: str | None = None


class RepositorySearchIn(BaseModel):
    """A credential to list repositories with: typed beside its host, or a project's stored one,
    never both. Nothing in it is stored."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["app", "token", "gitlab"]
    #: A project of the organization, whose stored credential of this kind to use.
    project_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    base_url: str | None = Field(default=None, max_length=2048)
    ca_bundle: str | None = Field(default=None, max_length=MAX_CA_CHARS)
    app_id: str | None = Field(default=None, max_length=100)
    private_key: SecretStr | None = Field(default=None, max_length=8192)
    token: SecretStr | None = Field(default=None, max_length=4096)


class RepositorySearchRow(BaseModel):
    full_name: str
    private: bool
    default_branch: str | None = None


class RepositorySearchOut(BaseModel):
    repositories: list[RepositorySearchRow]
    #: The credential reaches more than are listed.
    truncated: bool = False


class ProvenRepositoryOut(_Out):
    id: int
    full_name: str


class GitHubAppOut(BaseModel):
    """The deployment's GitHub App, and what the caller's own sign-in to it proved."""

    available: bool
    slug: str = ""
    #: The GitHub login of an unexpired proof; None without one.
    login: str | None = None
    repositories: list[ProvenRepositoryOut] = []
    #: GitHub listed more than was read.
    truncated: bool = False
    expires_at: datetime | None = None


class GitHubPermissionOut(BaseModel):
    scope: str
    access: str


class GitHubConnectionOut(BaseModel):
    mode: Literal["app", "token", "factorial"] | None
    app_id: str
    bot_login: str
    installations: dict[str, int]
    private_key_set: bool
    webhook_secret_set: bool
    token_set: bool
    #: Where GitHub is told to deliver this project's webhooks; empty before a mode is chosen,
    #: and in mode `factorial`, whose webhook is the deployment's.
    webhook_url: str
    base_url: str = ""
    ca_bundle_set: bool = False


class TicketSourceOut(_Out):
    id: int
    project_id: int
    kind: str
    external_ref: str
    webhook_secret_ref: str | None = None
    last_polled_at: datetime | None = None
    created_at: datetime


class ProcessVersionSyncIn(BaseModel):
    """Snapshot every lane under `.factorial/processes/` straight out of the project's repo
    (design.md §2.8).

    `ref` is a branch, tag or sha; `None` means the project's `factorial` branch. It is resolved
    to a concrete sha before anything is read, and that sha pins both the snapshot and every
    agent referenced.
    """

    ref: str | None = None


class ProcessVersionOut(_Out):
    id: int
    project_id: int
    #: Which lane this snapshot belongs to — the config's own `name:`.
    process_key: str
    #: The repository and commit this snapshot was read from, and its identity: `(project, repo,
    #: lane, sha)` is unique. Routes still address a row by `id`, which is shorter and already
    #: indexed. A repository other than the project's is a version that is no longer offered.
    source_repo: str
    source_commit_sha: str
    #: When the last sync stopped finding this lane's file, or a sync of another repository ran. A
    #: retired lane keeps every snapshot it had; it is simply not selectable (design.md §4). NULL
    #: is offered only while `source_repo` is the project's repository.
    retired_at: datetime | None = None
    #: The ref the sync asked for, `factorial` when none was named; NULL = the repo's default
    #: branch (rows before issue #248). The version table shows it,
    #: and the sync form offers the newest one back rather than making an operator retype it.
    source_ref: str | None = None
    #: Who adopted this snapshot's commit, when it was a direct push an operator vouched for.
    adopted_by: str | None = None
    #: When a sync last landed on this snapshot; the newest per lane is current.
    activated_at: datetime
    created_at: datetime


class ProcessSyncResultOut(BaseModel):
    """What one sync did to one lane: `created`, `unchanged` or `retired` (decision 38)."""

    process: str
    outcome: Literal["created", "unchanged", "retired"]
    #: The row to address in `/process-versions/{version_id}`; absent for `retired`.
    version_id: int | None = None


class DefaultProcessMovedOut(BaseModel):
    """The default lane this sync re-pointed, because the commit no longer offers the old one.

    Present only when it happened. The alternative was refusing the sync until the operator
    changed the setting, which the Process config page cannot do for a lane the repo has retired.
    """

    previous: str
    now: str


class ProcessSyncOut(BaseModel):
    """One sha, one row per lane, plus what the snapshots could not prove.

    Still a 201: sync's contract is that every process parsed and its agents were pinned. Whether
    those agents have usable manifests is a different question, and one it never asked before —
    `upsert_agent_rows` pins by convention, without reading a manifest, so a repo whose `agents/`
    folder is missing or half-written synced clean and failed at the first spawn.
    """

    sha: str
    results: list[ProcessSyncResultOut]
    #: One line per referenced agent that does not resolve at the synced sha; empty means sound.
    #: Deduplicated across lanes, which usually share agents. Absent and present-but-unparseable
    #: read the same here, on purpose: an unfilled scaffolded stub is the likelier failure,
    #: because the file existing looks like completion.
    agent_warnings: list[str] = Field(default_factory=list)
    #: Set when the commit retired the lane `project.settings.default_process` named, and the
    #: sync moved the default to one the commit offers. Null when the default did not move.
    default_process_moved: DefaultProcessMovedOut | None = None


class ProcessSummary(BaseModel):
    """One available lane, as the Process config page and the label help list it."""

    process_key: str
    #: True for the lane `project.settings.default_process` names — what an issue carrying no
    #: process label enters.
    is_default: bool
    #: The exact label that selects this lane, so it can be copied rather than retyped.
    selection_label: str
    latest: ProcessVersionOut


class DefaultProcessIn(BaseModel):
    """`null` clears the default; a project with lanes and no default requires every issue to
    carry its own process label."""

    process_key: str | None = None


class ListChange(BaseModel):
    """Entries to add to and remove from one settings list, applied to its current value."""

    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


class NotesChange(BaseModel):
    """Notes to set (by host; an empty note deletes) and hosts whose note to delete."""

    set: dict[str, str] = Field(default_factory=dict)
    remove: list[str] = Field(default_factory=list)


class PermitsChange(BaseModel):
    """A change to a project's E2B permits (decision 25), applied on the server to the settings
    as they stand. The page sends what changed, never the whole object, so two saves in flight
    cannot overwrite each other and an Undo is the reverse change."""

    runtime_allowlist: ListChange | None = None
    egress_allowlist: ListChange | None = None
    egress_notes: NotesChange | None = None


class TrackerConnectionIn(BaseModel):
    """The credentials of a project's tracker that is not its code host: one value for each name
    the tracker declares, and no other. Write-only (`TrackerConnectionOut`). `settings` are the
    tracker's non-secret settings, for a tracker that keeps some; None keeps the stored ones."""

    values: dict[str, SecretStr]
    settings: dict[str, object] | None = None


class TrackerConnectionOut(BaseModel):
    """Which of the tracker's credentials are stored, never a value; the non-secret settings it
    keeps; and the URL its webhook is registered at, empty for a tracker without one or a
    deployment with no public address."""

    kind: str
    stored: dict[str, bool]
    settings: dict[str, object] = Field(default_factory=dict)
    webhook_url: str = ""


class SettingFieldOut(BaseModel):
    name: str
    label: str
    kind: str
    required: bool
    help: str
    choices: list[str]
    default: str | None


class TrackerOut(BaseModel):
    """An installed tracker, as the dashboard draws its ticket-source form."""

    kind: str
    name: str
    code_host: bool
    ref_label: str
    ref_example: str
    credentials: list[str]
    settings_key: str | None
    fields: list[SettingFieldOut]
    webhook: bool
    #: Which of `credentials` its webhook deliveries are signed with; None without a webhook.
    webhook_credential: str | None = None
    #: How many assignees one ticket holds; None for no limit.
    max_assignees: int | None
    #: Labels need no definition: the tracker makes one when a ticket first carries it.
    labels_defined_on_use: bool


class TrackerUserOut(BaseModel):
    """One entry of the map: a code-host login, its tracker user, and the tracker's name for that
    user; None when the tracker does not know the id, or did not answer."""

    login: str
    user: str
    name: str | None


class TrackerUsersOut(BaseModel):
    entries: list[TrackerUserOut]


class TrackerPersonOut(BaseModel):
    """Someone the tracker can assign, as a search finds them."""

    id: str
    name: str


class TrackerUsersChange(BaseModel):
    """A change to a project's `tracker_users`, applied to the map as it stands: `set` gives a
    code-host login its tracker user, and `remove` takes a login's away. Logins match without
    regard to case."""

    set: dict[str, str] = Field(default_factory=dict)
    remove: list[str] = Field(default_factory=list)


class PendingIssueOut(BaseModel):
    """One open issue the admission pass declines, and why.

    Recomputed per request, never read back from the event log: an append-only row says what
    happened and cannot say whether it is still happening, which is the only question an operator
    waiting on their issue is asking.
    """

    external_key: str
    title: str
    #: The lane the issue selected, when selection got that far. `None` for a selection refusal.
    process_key: str | None = None
    #: `not_ready` is the ordinary state of an issue nobody has marked for the factory; the other
    #: three are misconfiguration and each also appends one `admission_refused` event.
    reason: Literal["no_default", "unknown_process", "ambiguous_process", "not_ready"]
    detail: str
    #: The leaves of the lane's `entry.when` that are still false, one line each. Empty for the
    #: three refusals, which never reached a lane whose entry condition could be evaluated.
    awaiting: list[str] = []
    #: `awaiting` in words (`predicates.needs`), for a person.
    needs: list[str] = []


class ProcessVersionDetailOut(ProcessVersionOut):
    """One version WITH its snapshot — the list route omits bodies on purpose."""

    content: dict[str, Any]


class ProcessVersionRawOut(BaseModel):
    """The version as YAML text. `repo` = the file at the pinned commit, comments and all;
    `snapshot` = the stored parse re-emitted, when there is no pin or no App to read with."""

    content: str
    source: Literal["repo", "snapshot"]


class ConfigFileOut(BaseModel):
    """One file of the pinned `.factorial/`, with what the explorer draws beside its name."""

    path: str
    kind: Literal["process", "agent", "prompt", "skill", "mcp", "other"]
    #: How this file stands against the repo's head. `unknown` when the head could not be read —
    #: never an optimistic `same`, because a silent "no drift" is the one wrong answer here.
    drift: Literal["same", "differs", "added", "removed", "unknown"]
    #: Why this file cannot be used, if it cannot. Only agent manifests carry one today, and only
    #: for agents the pinned process actually names.
    warning: str | None = None
    #: The file's git blob at the pinned commit, which an edit sends back as its base. `None` for a
    #: file only the head has.
    sha: str | None = None


class ConfigFilesOut(BaseModel):
    """The pinned config folder as a flat list; the client nests it by path segment."""

    config_dir: str
    pinned_sha: str
    #: `None` when the head could not be read, which is also when every `drift` is `unknown`.
    head_sha: str | None = None
    files: list[ConfigFileOut]


class AgentDetailOut(BaseModel):
    """One agent a version's process names, read at its pinned commit. When the manifest does not
    resolve, only `name` and `warning` are set."""

    name: str
    warning: str | None = None
    model: str | None = None
    max_turns: int | None = None
    skills_local: list[str] = Field(default_factory=list)
    skills_shared: list[str] = Field(default_factory=list)
    #: Names from `.mcp.json`; a legacy pin's local and shared servers, together.
    mcp: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    #: `None` when the manifest asks for nothing, which means the default profile — not no access.
    permissions: dict[str, str] | None = None


class ConfigFileContentOut(BaseModel):
    """One config file's text at a commit: a pinned one, or the `factorial` head."""

    path: str
    content: str
    #: Set only for a read at the `factorial` head: the head and the file's blob there.
    head_sha: str | None = None
    blob_sha: str | None = None


class LabelSpecOut(BaseModel):
    name: str
    color: str
    description: str
    #: None when the project has no GitHub connection: expected, not verified.
    exists: bool | None = None


class LabelsListOut(BaseModel):
    labels: list[LabelSpecOut]


class ProcessValidateIn(BaseModel):
    """Raw `process.yaml` text, validated without storing anything."""

    content: str = Field(min_length=1, max_length=MAX_CONFIG_CHARS)


class ConfigIssueOut(BaseModel):
    """One problem in a config file, with the lines it is about when the server found them."""

    message: str
    #: The path the problem names (`steps.0.next`), for a reader with no line to go to.
    where: str | None = None
    #: 1-based and inclusive.
    line: int | None = None
    end_line: int | None = None


class LocatedWarningOut(LintWarning):
    """A lint warning, with the lines its `loc` names in the text it was found in."""

    line: int | None = None
    end_line: int | None = None


class ProcessValidateOut(BaseModel):
    """errors come from the parser (the config is unusable); warnings from the lint layer
    (the config parses green and would misbehave). `issues` is `errors` split into its problems,
    each with its lines, for an editor that marks them."""

    valid: bool
    errors: list[str] = Field(default_factory=list)
    issues: list[ConfigIssueOut] = Field(default_factory=list)
    warnings: list[LocatedWarningOut] = Field(default_factory=list)
    #: The parsed echo when valid — what previews draw from, so they render the server's read
    #: of the text rather than the client's.
    content: dict[str, Any] | None = None


class FileProposalOut(BaseModel):
    """One file the catalog could contribute, with everything the explorer needs to draw it."""

    path: str
    body: str
    component: str
    kind: Literal["agent", "skill", "mcp"]
    variant: str | None = None
    version: int
    #: The markers this file used and their values. The client compares them after a config
    #: edit to decide whether a body it has edited has gone stale; the server never trusts the
    #: copy that comes back, because it recomputes the proposal at submit anyway.
    facts: dict[str, str] = Field(default_factory=dict)
    #: Already in the target repo. The catalog never writes it; the operator changes it as an edit
    #: of the repo's own copy (`ConfigCommitIn.edits`).
    present_in_repo: bool = False


class VariantOfferOut(BaseModel):
    variant: str
    summary: str
    offered: bool
    default_on: bool
    reason: str | None = None
    paths: list[str] = Field(default_factory=list)


class ComponentOut(BaseModel):
    name: str
    kind: Literal["agent", "skill", "mcp"]
    variants: list[VariantOfferOut] = Field(default_factory=list)
    present_in_repo: bool = False
    #: The config names this agent. A shared skill or MCP server is here because a manifest
    #: declares it, which must read differently.
    referenced: bool = True


class ConfigPreviewIn(BaseModel):
    """Draft `process.yaml` to plan a scaffold from. Nothing is written."""

    content: str = Field(min_length=1, max_length=MAX_CONFIG_CHARS)


class ConfigPreviewOut(BaseModel):
    """What a commit of this content would create, before the operator commits to it."""

    files: list[FileProposalOut]
    components: list[ComponentOut]


class SelectedFileIn(BaseModel):
    path: str = Field(min_length=1)
    body: str = Field(max_length=MAX_CONFIG_CHARS)


class ConfigEditIn(BaseModel):
    """A file the config branch already has, rewritten by the operator. `base_sha` is the git blob
    the edit started from; the commit is refused if the branch no longer holds it."""

    path: str = Field(min_length=1)
    body: str = Field(max_length=MAX_CONFIG_CHARS)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class ConfigDeleteIn(BaseModel):
    """A file the config branch has, removed by the operator. `base_sha` is the git blob the
    operator saw; the commit is refused if the branch holds another."""

    path: str = Field(min_length=1)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class ConfigCommitIn(BaseModel):
    """The `process.yaml` to commit, and the files the operator assembled.

    `content` is committed byte for byte. `files` may name only paths the server's own proposal
    for `content` contains (tech-stack decision 33); the process file always comes from `content`,
    so the committed config is the one that was parsed. `edits` may name only files the branch
    holds under `.factorial/`, each at the blob it started from. `created` may name only paths
    under `.factorial/` made of safe names, where the branch has nothing at, above or inside.
    `deleted` may name only paths under `.factorial/`; one the branch holds must be at the blob
    it names, and one the branch no longer holds is skipped.
    """

    content: str = Field(min_length=1, max_length=MAX_CONFIG_CHARS)
    files: list[SelectedFileIn] = Field(default_factory=list)
    edits: list[ConfigEditIn] = Field(default_factory=list)
    created: list[SelectedFileIn] = Field(default_factory=list)
    deleted: list[ConfigDeleteIn] = Field(default_factory=list)
    #: The head the draft was read at; the commit is refused if the branch has moved since.
    expected_head: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")


class RestorePreviewOut(BaseModel):
    """What restoring the config folder to a synced version would do to the branch head."""

    target_sha: str
    head_sha: str
    writes: list[str]
    deletes: list[str]
    #: Processes the head offers and the version does not: the sync retires them.
    retires: list[str]
    #: The head already holds the version's folder.
    unchanged: bool


class ConfigRestoreIn(BaseModel):
    """A version row to restore the folder to, and the head the preview was drawn against. The
    request names no path and no commit: both come from the row."""

    version_id: int = Field(ge=1)
    expected_head: str = Field(pattern=r"^[0-9a-f]{40}$")


class DraftProblemOut(BaseModel):
    #: The config file the problem is in; null for the process text itself, or for a refusal that
    #: is about the branch.
    path: str | None = None
    message: str
    hint: str | None = None
    #: The path into the file the problem names, and its lines there (1-based, inclusive), when
    #: the problem is in one file and the server found them.
    where: str | None = None
    line: int | None = None
    end_line: int | None = None


class DraftCheckOut(BaseModel):
    """A commit's own checks on a draft, as a verdict. `valid` means the commit would be made."""

    valid: bool
    problems: list[DraftProblemOut] = Field(default_factory=list)
    warnings: list[LocatedWarningOut] = Field(default_factory=list)
    would_write: list[str] = Field(default_factory=list)
    would_delete: list[str] = Field(default_factory=list)


class ConfigBranchIn(BaseModel):
    """A seed takes no options: the branch always starts empty. Any field is a 422."""

    model_config = ConfigDict(extra="forbid")


class ConfigBranchOut(BaseModel):
    """The config branch a seed created, and the orphan commit it points at."""

    branch: str
    sha: str


class ComparedCommitOut(BaseModel):
    sha: str
    message: str
    #: The pusher's own git config: an agent sets it freely, so the page labels it claimed.
    author_name: str | None
    authored_at: str | None


class ComparedFileOut(BaseModel):
    path: str
    status: str
    additions: int | None = None
    deletions: int | None = None
    previous_path: str | None = None


class UnknownHeadOut(BaseModel):
    """What adopting the `factorial` head would vouch for: every commit since the newest one the
    sync guard accepts."""

    head_sha: str
    #: None when no factory commit sits under the head: the person is vouching for the tip alone.
    known_base: str | None = None
    commits: list[ComparedCommitOut]
    files: list[ComparedFileOut]
    total_commits: int
    #: The compare API lists at most 300 files; the compare link shows the rest.
    files_truncated: bool
    compare_url: str


class ConfigAdoptionIn(BaseModel):
    #: The head the person reviewed, in full. A short sha is refused: 28 bits is guessable.
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class ConfigAdoptionOut(BaseModel):
    sha: str
    #: False when the head was already known; nothing was recorded and it was synced again.
    adopted: bool
    #: Null when the sync failed after the adoption was recorded; `sync_error` says why.
    sync: ProcessSyncOut | None = None
    sync_error: str | None = None


class ConfigCommitOut(BaseModel):
    """The builder's commit on the config branch, and the sync of exactly that commit."""

    sha: str
    url: str
    branch: str
    #: False when the branch already held the draft: nothing was written and `sha` is the head
    #: that was synced again.
    committed: bool
    components: list[ComponentOut] = Field(default_factory=list)
    #: Every path the commit wrote, stubs included.
    written: list[str] = Field(default_factory=list)
    #: Every path the commit removed.
    deleted: list[str] = Field(default_factory=list)
    #: Null when the sync failed after the commit landed; `sync_error` then says why, and the
    #: operator can sync again from the configuration page.
    sync: ProcessSyncOut | None = None
    sync_error: str | None = None


class TemplateLaneOut(BaseModel):
    """One lane of a template: one process file of its folder."""

    key: str
    #: The whole process file, comments included. The editor sets its own `runtime:` line on it.
    yaml: str
    #: The parse, in a version snapshot's shape, so the gallery draws it with the same graph.
    content: dict[str, Any]
    #: What a first commit of it would write for each agent it names.
    agents: list[AgentDetailOut]


class ProcessTemplateOut(BaseModel):
    key: str
    title: str
    description: str
    #: Every process file in the template's folder, in name order; an import writes them all.
    lanes: list[TemplateLaneOut]


class ProcessTemplatesOut(BaseModel):
    templates: list[ProcessTemplateOut]
    #: What a new agent, skill, MCP server or process starts from: kind to file to body, with
    #: `__NAME__` where the typed name goes.
    shells: dict[str, dict[str, str]] = Field(default_factory=dict)


class PredicateOut(BaseModel):
    name: str
    min_args: int
    max_args: int
    #: Argument names in order; a trailing `?` marks an optional one.
    args: list[str] = Field(default_factory=list)


class VocabularyOut(BaseModel):
    """The closed registries, for pickers — config may only reference these."""

    predicates: list[PredicateOut]
    actions: list[str]
    placeholders: list[str]
    input_sources: list[str]
    compositions: list[str]
    step_kinds: list[str] = Field(default_factory=list)
    #: `factorial:<step>` is a pattern; the rest are the status labels.
    labels: list[str] = Field(default_factory=list)
    released_by_removal: list[str] = Field(default_factory=list)
    #: JSON schema per file kind: `process`, `agent`, `mcp_server`.
    schemas: dict[str, dict[str, Any]] = Field(default_factory=dict)


class SecretDeliveryIn(BaseModel):
    """How a run is supplied a secret (tech-stack decision 75): `env`, the default, or `header`
    with both egress fields."""

    sandbox_delivery: Literal["header", "env"] = "env"
    egress_host: str | None = None
    egress_header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")

    @model_validator(mode="after")
    def _route_matches_delivery(self) -> SecretDeliveryIn:
        routed = self.egress_host is not None or self.egress_header is not None
        if self.sandbox_delivery == "header":
            if self.egress_host is None or self.egress_header is None:
                raise ValueError("A header delivery needs both egress_host and egress_header.")
        elif routed:
            raise ValueError("egress_host and egress_header belong to a header delivery only.")
        return self


class SecretValueIn(SecretDeliveryIn):
    """Write-only. The value is encrypted on arrival and never read back out over the API. A
    write replaces the whole row, its delivery included."""

    value: str = Field(min_length=1)


class SecretName(BaseModel):
    name: str


class AlwaysEgressOut(BaseModel):
    """A host a sandbox run of the project reaches that its egress list does not hold."""

    host: str
    purpose: str
    #: Reached only when an agent uses it (an MCP server), not on every run.
    when_used: bool = False


class SecretDeliveryOut(BaseModel):
    """A project secret's sandbox delivery. Never the value."""

    name: str
    mode: Literal["header", "env"]
    host: str | None = None
    header: str | None = None


class SecretList(BaseModel):
    names: list[str]
    deliveries: list[SecretDeliveryOut] = []


class RuntimeProvidedSecret(BaseModel):
    """A declared key the process's runtime owns outright (tech-stack decision 36): the project
    store is never read for it, so the page labels the row instead of asking for a value."""

    name: str
    runtime_slug: str
    #: Whether the runtime can supply it. False is the readiness row's blocker. A
    #: platform-minted type reports True without a stored row.
    stored: bool
    #: Open tickets pinned to a snapshot that still takes this key from the project store — one
    #: naming no runtime, or a runtime whose type owns a different key. Config is pinned per
    #: ticket, so the latest version naming the runtime does not retire the copy for them.
    open_tickets_reading_copy: int = 0


class OrganizationSettings(BaseModel):
    """`organization.settings`, validated on read and on write (design.md §7.19); `extra="forbid"`
    keeps out anything undeclared. A server-owned field is read here, never written by PATCH."""

    model_config = ConfigDict(extra="forbid")

    #: Set when the organization deletes the Factorial Managed runtime (decision 117).
    managed_runtime_removed: bool = False


class OrganizationOut(_Out):
    """An organization (design.md §2.11). `slug` is the URL's key and never changes. `role` is
    the caller's, null for the operator and while multi-org is off (design.md §7.19)."""

    slug: str
    name: str
    project_count: int
    runtime_count: int
    updated_by: str
    created_at: datetime
    updated_at: datetime
    role: str | None = None
    #: Active runs the organization may have at one time on the Factorial Managed Key; 0 when the
    #: key is not available to it, null when the deployment provides none.
    managed_sandbox_limit: int | None = None
    #: Hours a week on the managed key; null when unlimited or the deployment sets none.
    managed_weekly_hours: int | None = None
    #: Whether the organization gets the deployment's weekly hours (its account's first does).
    free_compute: bool = True
    #: With billing on, whether a trial or a paid period lets its work start; null while billing
    #: is off, as are the two dates.
    billing_access: Literal["trial", "paid", "none"] | None = None
    trial_ends_at: datetime | None = None
    paid_until: datetime | None = None
    #: Whether Stripe knows it, so an owner can reach the portal without access (a failed
    #: renewal) as well as with it.
    billing_customer: bool | None = None
    #: The deployment's trial length in days, for the plan's card.
    trial_days: int | None = None


class OrganizationDetail(OrganizationOut):
    """One organization, with what the caller may do in it, so the dashboard hides the rest.
    `settings` is null for a caller who cannot change them."""

    settings: OrganizationSettings | None
    permissions: list[str]


class OrganizationPatch(BaseModel):
    """The name only: the slug is in every org-scoped URL and every link a person kept."""

    name: str = Field(min_length=1, max_length=200)


class OrganizationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=3, max_length=40)


class RoleOut(BaseModel):
    key: str
    name: str
    description: str
    permissions: list[str]


class PermissionOut(BaseModel):
    key: str
    description: str


class MemberOut(_Out):
    user_id: int
    email: str
    name: str
    role: str
    #: False for an account that has only signed in with a password: nothing proved its email
    #: (design.md §7.19, accepted cost 1).
    verified: bool
    added_by: str
    created_at: datetime


class MemberPatch(BaseModel):
    role: str = Field(min_length=1, max_length=64)


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: str = Field(min_length=1, max_length=64)


class InviteOut(BaseModel):
    id: int
    email: str
    role: str
    created_by: str
    created_at: datetime
    expires_at: datetime


class InviteCreated(InviteOut):
    """The link is in this answer only: the database keeps the token's digest."""

    path: str
    url: str | None


class InvitePreviewOut(BaseModel):
    organization_slug: str
    organization_name: str
    role: str
    created_by: str
    expires_at: datetime
    for_you: bool


class InviteAccepted(BaseModel):
    organization_slug: str
    role: str


class ProjectIn(BaseModel):
    name: str = Field(min_length=1)
    github_repo: str = Field(min_length=1)

    _normalize_github_repo = field_validator("github_repo", mode="before")(normalize_repo)

    @model_validator(mode="after")
    def _check_github_repo(self) -> ProjectIn:
        # The origin only says which URL prefix to strip; `create_project` checks the host.
        self.github_repo = checked_repo(
            self.github_repo,
            gitlab=_gitlab_settings(self.settings),
            origin=github_host(self.settings).web_origin,
        )
        return self

    description: str | None = None
    #: Project-level knobs (data-model.md "Project settings"), among them `mcp_allowlist`,
    #: `permission_ceiling` and `default_process`. Extra keys are allowed so new knobs need no
    #: migration.
    #: `mcp_allowlist` is a boundary rather than a knob: it is what permits a repo's declared MCP
    #: servers to run at all (design.md §7.5).
    settings: dict[str, Any] = Field(default_factory=dict)

    _check_settings = field_validator("settings")(_checked_settings)


class ProjectPatch(BaseModel):
    """Partial update. Every field is optional and `None` means "leave it alone", so there is no
    way to clear `description` — an explicit empty string does that."""

    name: str | None = Field(default=None, min_length=1)
    description: str | None = None
    #: Shape-checked by `update_project` with `checked_repo`: which forge's shape applies is the
    #: host the project is left on, which the body alone does not say.
    github_repo: str | None = Field(default=None, min_length=1)

    _normalize_github_repo = field_validator("github_repo", mode="before")(normalize_repo)
    settings: dict[str, Any] | None = None

    _check_settings = field_validator("settings")(_checked_settings)


class ForgeDisplayOut(_Out):
    """Link templates and nouns for the project's code host. The UI uses this instead of
    branching on the forge kind."""

    kind: str
    name: str
    origin: str
    pull_noun: str
    pull_path: str
    tree_path: str
    commit_path: str


class TrackerDisplayOut(_Out):
    """How the project's tracker names and links its tickets, whichever host keeps them. The UI
    uses this instead of building a ticket link from the code host."""

    kind: str
    name: str
    ticket_noun: str
    #: The ticket's page, with `{key}` where the key goes.
    ticket_url: str
    new_ticket_url: str | None = None


class ProjectOut(_Out):
    id: int
    #: The owning organization's slug (`Project.organization_slug`), for org-scoped links.
    organization: str = Field(validation_alias=AliasChoices("organization", "organization_slug"))
    name: str
    github_repo: str
    description: str | None = None
    settings: dict[str, Any]
    #: The admission switch (db.models.Project.active) — not "is anything running".
    active: bool
    created_at: datetime
    forge: ForgeDisplayOut | None = None
    #: None for a tracker this deployment does not install, and on a route that does not send it.
    tracker: TrackerDisplayOut | None = None


class ProjectPatched(ProjectOut):
    #: The GitLab secrets removed because the write named another server, which
    #: needs its own, or left GitLab.
    removed_secrets: list[str] = []


class ProjectListItem(ProjectOut):
    #: What the project reacts to; None until one is saved.
    ticket_source: TicketSourceOut | None = None


#: The requirements the configuration page renders a row for, in the order it renders them: the
#: App's access, the config branch and its rules, the ones the orchestrator owns, then the ones
#: that live in the target repo.
ReadinessKey = Literal[
    "app_access",
    "config_branch",
    "config_branch_rules",
    "ticket_source",
    "tracker",
    "tracker_webhook",
    "github_connection",
    "github_webhook",
    "process_config",
    "secrets",
    "runtime",
    "labels",
    "branch_protection",
    "ci_workflows",
    "gate_approvers",
    "tracker_users",
]


class ReadinessCheck(BaseModel):
    """One rule a requirement holds, read on its own: a branch protection setting, say. Present
    only when the read succeeded, so a check is a pass or a fail and never a shrug.

    `remedy` fixes this check and no other, so running it never rewrites a setting someone made
    on purpose.
    """

    key: str
    title: str
    description: str
    passed: bool
    remedy: str | None = None
    link: str | None = None


class ReadinessItem(BaseModel):
    """One requirement's verdict, shaped for a checklist rather than a warning box.

    Four states, not two. `ok` and `blocked` are the verdicts `blockers` already carried; `warn`
    is a real defect that provably does not stop admission (a missing label — bootstrap step
    6 — is not provably fatal); `unknown` is the one the prose lists could not express. Every
    GitHub-backed probe degrades rather than raising, so "the App is unconfigured" and "GitHub
    timed out" have to render as neither a tick nor a cross. Collapsing `unknown` into `blocked`
    would report an outage as a defect and send someone to fix working config.

    `summary` is the one-line state for the row; `detail` carries the old prose and is set only
    when something is wrong; `remedy` is a shell command to copy, for the rows whose fix lives
    outside the orchestrator's granted permissions.
    """

    key: ReadinessKey
    #: Which lane this row is about, when the requirement is lane-specific. Only `runtime` sets
    #: one: an unusable Runtime stops its own lane and no other, so blurring several lanes into
    #: one verdict would hide a broken lane or block a whole project over an unused one. Rows are
    #: therefore identified by `(key, process)`, not by `key` alone.
    process: str | None = None
    #: The slug that process names. Only `runtime` rows set one.
    runtime_slug: str | None = None
    #: The slug again, set only when no runtime row has it: the row offers a switch.
    missing_runtime: str | None = None
    #: The logins with no tracker user, set only by a `tracker_users` row that warns: the editor
    #: offers each one.
    missing_logins: list[str] | None = None
    state: Literal["ok", "blocked", "warn", "unknown"]
    summary: str
    detail: str | None = None
    remedy: str | None = None
    #: Where a human goes to fix this, when that place is a GitHub settings page rather than a
    #: command. Only `app_access` sets one: installing an App and choosing its repositories is
    #: not something the App can do for itself.
    link: str | None = None
    #: The rules this row is the verdict of, each with its own fix. Only the two branch rows set
    #: them: a protection rule has several settings, and a reader fixes one at a time.
    checks: list[ReadinessCheck] = Field(default_factory=list)


class LabelsCreated(BaseModel):
    """What `POST /projects/{id}/labels` actually created — never what it expected to."""

    created: list[str]



class EgressMenuOut(_Out):
    """One Add-menu entry: hosts that are added together."""

    label: str
    hosts: list[str]

class ProjectDetail(ProjectOut):
    """A project plus what the UI needs to decide whether it can be activated.

    `blockers` is the readiness verdict — empty means `PUT /active {true}` will succeed —
    computed the same way the activation endpoint checks. `warnings` is advisory, best-effort
    facts ("not checked" notes when a pinned manifest cannot be read) that never gate
    activation, which is why they are a separate list.

    The rows that read live repo state answer on `GET /projects/{id}/readiness` instead, so the
    page's first paint does not wait on GitHub. They are absent here, never empty-valued.
    """

    ticket_source: TicketSourceOut | None = None
    #: Every lane a ticket could be admitted into right now, each with the version it would pin.
    #: Retired lanes are absent: version history is not a menu (design.md §4).
    processes: list[ProcessSummary] = Field(default_factory=list)
    #: The lane an issue carrying no process label enters. `None` means every issue must name
    #: one, which is allowed and is what an operator gets after clearing the default.
    default_process: str | None = None
    ticket_count: int
    open_ticket_count: int
    #: Tickets sent off the floor (decision 29). Counted apart from `open_ticket_count`
    #: because an exit sets `closed_at`, so without this the caller's
    #: `ticket_count - open_ticket_count` reads every exited ticket as done.
    exited_ticket_count: int
    secret_names: list[str]
    #: Every key the pinned manifests declare (`GH_TOKEN` included), from the same probe that
    #: computes the secrets blocker — so the page can draw one row per key with its provenance.
    declared_secrets: list[str] = Field(default_factory=list)
    #: The vendor key the named runtime provides, when the process names one that exists.
    runtime_provided_secrets: list[RuntimeProvidedSecret] = Field(default_factory=list)
    #: How each stored key is supplied to a run.
    secret_deliveries: list[SecretDeliveryOut] = Field(default_factory=list)
    #: The hosts every sandbox run of this deployment may reach, which no project can remove
    #: (`FACTORIAL_RUNTIME__ALLOWED_EGRESS`).
    allowed_egress: list[str] = Field(default_factory=list)
    #: What a new project's egress list starts with: `egress_host` rows marked default.
    default_egress: list[str] = Field(default_factory=list)
    #: Each `egress_host` row's label, by host.
    egress_purposes: dict[str, str] = Field(default_factory=dict)
    #: The project's own note on a host it lists, by host; shown over the purpose.
    egress_notes: dict[str, str] = Field(default_factory=dict)
    #: The Add menu's entries, from `egress_host.menu_group`, in `position` order.
    egress_menu: list[EgressMenuOut] = Field(default_factory=list)
    #: The forge, harness and permitted MCP hosts its sandbox runtimes reach; empty when no lane
    #: runs in a sandbox. From the current config: in-flight tickets keep their pinned
    #: runtimes.
    always_egress: list[AlwaysEgressOut] = Field(default_factory=list)
    blockers: list[str]
    warnings: list[str] = Field(default_factory=list)
    #: The repo-side rows `GET /readiness` will return, so the page holds their places from its
    #: first paint instead of inserting rows when the probes answer.
    probe_keys: list[ReadinessKey] = Field(default_factory=list)
    #: The same facts as `blockers` + `warnings`, one row per requirement including the passing
    #: ones. `blockers` is a projection of these rows, not a parallel computation — see
    #: `readiness.blockers`. Repo-side rows are on `ProjectReadiness`.
    readiness: list[ReadinessItem] = Field(default_factory=list)


class ProjectReadiness(BaseModel):
    """The readiness rows whose verdict comes from a live GitHub read, and their notes.

    Its own response because it is its own wait: each costs a round trip and none of them can
    refuse an activation, so making the project page hold for them bought a slower first paint
    and no extra certainty. Only `app_access` reaches `blocked`, for a repo outside the
    installation, and that still gates nothing. The configuration pages ask for them; nothing
    else needs them.

    Shaped like the fields it was cut from — a row list and a warning list — so a reader of
    either payload reads the same two things.
    """

    readiness: list[ReadinessItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ProjectActiveIn(BaseModel):
    active: bool
