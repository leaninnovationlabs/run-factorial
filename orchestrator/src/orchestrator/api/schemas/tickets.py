from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    field_validator,
)

from orchestrator.api.schemas.common import _Out
from orchestrator.api.schemas.overview import SandboxWaitOut

__all__ = [
    "ActivityTurnOut",
    "ApprovalOut",
    "ApproveIn",
    "ChangeRequestIn",
    "ChangeRequestOut",
    "CompletionIn",
    "CompletionOut",
    "ConflictFixIn",
    "ConflictFixOut",
    "ExitIn",
    "GatePullRequestOut",
    "InspectOut",
    "PinOut",
    "PreviewIn",
    "PreviewLinkOut",
    "PreviewOut",
    "RestartBlockerOut",
    "RestartIn",
    "RestartPrOut",
    "RestartPreviewOut",
    "RestartRunOut",
    "ReviewOut",
    "RunActivityResponse",
    "StepRunOut",
    "TerminalIdleOut",
    "TerminalOut",
    "TerminalParkedOut",
    "TicketDetail",
    "TicketIssueOut",
    "TicketListItem",
    "TicketListResponse",
    "TicketProcessOut",
    "TimelineEntryOut",
    "TimelineResponse",
    "ToolCallOut",
]


# ------------------------------------------------------------------------------- tickets


class CheckOut(_Out):
    """One predicate call of a run's acceptance and whether it held; null when the verdict never
    reached it."""

    call: str
    holds: bool | None


class StepRunOut(_Out):
    id: int
    step_name: str
    kind: str
    attempt: int
    status: str
    failure_reason: str | None = None
    decided_by: str | None = None
    runtime_run_id: str | None = None
    #: The substrate the run's manifest DECLARES (`RUNTIME_KINDS`), not necessarily the one that
    #: executed it — a deployment may run a manifest on a substrate it does not name. The
    #: executing substrate is in the `agent_spawned` event's `runtime`. NULL for gates and actions.
    runtime_kind: str | None = None
    #: The model id the run was specced with, stamped at spawn. NULL for gates and actions.
    model: str | None = None
    input_tokens: int | None = None
    #: The cache-read part of `input_tokens`, when the substrate reported one.
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    #: `reported` when the substrate measured `cost_usd`, `estimated` when the worker priced the
    #: tokens at list (`worker.pricing`, decision 34), NULL with `cost_usd` when neither could.
    cost_source: str | None = None
    #: Why this attempt exists: `reject_rerun` is rework a gate asked for and `redo` rework a
    #: person did, `retry` a re-run after a failure or a human release, `next` / `admission` /
    #: `restart` the step's first run. NULL for a row older than revision 0023 that no
    #: `step_entered` names.
    entered_by: str | None = None
    #: Who forced the run past its failed conditions (decision 78). The run's `status` then
    #: reads `succeeded`; a reader that shows outcomes splits on this.
    forced_by: str | None = None
    #: Set aside by a redo: history, not where the ticket stands.
    superseded_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime
    #: The ticket generation the run belongs to (`TicketDetail.generation`). The loop acts on
    #: the current generation's runs only.
    generation: int
    #: A gate run that a conflict send-back ended, not a reviewer: its `status` reads `rejected`.
    conflict_send_back: bool = False
    #: The per-call results of the run's newest acceptance event that recorded them. Null
    #: for a run none recorded: a gate, or a run older than the record.
    checks: list[CheckOut] | None = None
    #: On a WAITING merging gate, the pull request's last recorded state: `conflicting` or
    #: `behind`; null when it was last read clean, was never read, or the run is not that gate.
    mergeability: Literal["conflicting", "behind"] | None = None
    #: The branch the pull request merges into, from the gate's newest mergeability reading.
    base_ref: str | None = None
    #: The waiting gate merges and its lane has a step to send the work to: Fix conflicts applies.
    can_fix_conflict: bool = False
    #: A conflict-fix request waits for the loop to answer it.
    conflict_fix_pending: bool = False


class PinOut(_Out):
    """A process snapshot: its row, and the commit it was read from."""

    process_version_id: int
    sha: str


class TicketDetail(_Out):
    id: int
    project_id: int
    #: The project's organization's slug, for org-scoped links.
    organization: str
    external_key: str
    #: The observed issue title, as `TicketListItem` carries it. NULL for a ticket that has not
    #: ticked since revision 0005, so the page falls back to the issue number.
    title: str | None = None
    process_version_id: int
    #: The commit the pinned snapshot was read from.
    process_sha: str
    #: The lane this ticket was pinned into at admission, for the badge beside its name. Read
    #: from the pinned snapshot, so it cannot drift with the project's default or its labels.
    process_key: str
    #: The lane's current snapshot, null once the lane is retired. When it is not the pin,
    #: `POST /tickets/{id}/restart` would move the ticket onto it.
    lane_head: PinOut | None
    #: 1 at admission, and one more per restart. `step_runs` holds every generation's runs.
    generation: int
    owner_at_admission: str
    #: `current_step` + `status` is the pipeline status (data-model.md); issue labels are a
    #: projection of it, never the other way round.
    current_step: str
    status: str
    admitted_at: datetime
    closed_at: datetime | None = None
    #: Non-null means the loop has stopped leasing this ticket (decision 31) — see
    #: `POST /tickets/{id}/requeue`, the operator's way back.
    quarantined_at: datetime | None = None
    #: Passes that raised in a row. Non-zero is why `POST /tickets/{id}/refresh` answers 409.
    consecutive_failures: int = 0
    #: See `TicketListItem.park_reason`.
    park_reason: str | None = None
    #: The step a Redo pressed now would start again (`worker.redos.redo_target`), or null where
    #: Redo is not offered.
    redo_target: str | None = None
    #: The current step's preconditions in words (`predicates.words.describe`), from the pinned
    #: snapshot: what the step waits on before it starts. Names them, never says which is false,
    #: which only an evaluation against GitHub can.
    waiting_on: list[str] = []
    #: Set while the ticket waits for a sandbox on the Factorial Managed Key: its start is held
    #: by a limit and no attempt is spent (`events.sandbox_waits`). Null otherwise.
    sandbox_wait: SandboxWaitOut | None = None
    step_runs: list[StepRunOut]


class RequestOut(_Out):
    """Exit, re-enter, restart, interrupt, resume, requeue: recorded, and 202 either way. The
    request waits for the pass it woke, so the page's refetch shows that pass (`api.wakes`)."""

    status: str
    #: A pass that claimed the ticket after the request has released it. False when the wait ran
    #: out first, or when nothing was woken because the ticket is failing.
    landed: bool


class RestartRunOut(_Out):
    """A run a restart cancels, or a parked session it abandons."""

    step: str
    attempt: int
    kind: str


class RestartPrOut(_Out):
    """An open pull request of the ticket's, which a restart closes."""

    number: int
    url: str
    head: str
    base: str


class RestartBlockerOut(_Out):
    """Why a restart would be refused: `done`, `quarantined`, `lane_retired` or `issue_closed`."""

    reason: str
    detail: str


class RestartPreviewOut(_Out):
    """`GET /tickets/{id}/restart/preview`: what a restart would do now, read live off the forge.
    Advisory: the worker recomputes it from its own observation when it answers the request."""

    #: The ticket's pin, and the lane head a restart lands on: null when the lane is retired.
    current: PinOut
    target: PinOut | None
    #: The pin is the head, so a restart needs `allow_current_pin`.
    current_pin: bool
    #: The latest run at the current step while it is live: the restart cancels it.
    live_run: RestartRunOut | None
    #: An interrupted or idle-parked session at the current step: the restart abandons it.
    parked_run: RestartRunOut | None
    close_prs: list[RestartPrOut]
    delete_branches: list[str]
    #: Pull requests of the ticket's already merged into a branch it does not own, such as
    #: `main`. A warning, not a blocker: a fresh start may repeat that work, and only a person
    #: can say whether it still matters, so the request must carry `allow_merged`.
    merged_outside: list[RestartPrOut]
    blockers: list[RestartBlockerOut]


class PreviewLinkOut(_Out):
    """One published URL. `service` is null for a URL an outside producer published."""

    service: str | None
    url: str


class OutputEntryOut(_Out):
    """One entry of a run's outputs: a file its step declares (`preview.files`, decision 71) as
    the worker recorded it for the run, and the signed link that serves it (decision 58). `kind`
    is an open string, so a reader that meets a kind it does not know can still show the entry by
    its label and links. `pending` until the worker has looked."""

    kind: str
    #: The declared path template; for a file a pattern matched, the template and the path joined
    #: by `#`. It names the entry across attempts.
    key: str
    label: str
    status: Literal["pending", "published", "missing", "ambiguous", "lookup_failed"]
    path: str | None = None
    commit: str | None = None
    size: int | None = None
    #: Over the size the API serves: linked on GitHub, never framed.
    too_large: bool = False
    matches: list[str] = Field(default_factory=list)
    reason: str | None = None
    #: The signed link the frame loads, relative to the API; only for a file it will serve.
    url: str | None = None
    #: The file on the forge: on a GitLab project, its GitLab page. The name predates GitLab.
    github_url: str | None = None
    #: Whether this attempt changed the file; null where the record could not tell.
    changed: bool | None = None
    #: The pattern's label, on every entry a pattern gives; null for a file named exactly.
    group: str | None = None
    #: How many files the pattern matched, shown or not.
    group_total: int | None = None
    #: The pattern's folder on GitHub at the attempt's commit, where every file it matched is.
    group_url: str | None = None


class ChangedFileOut(_Out):
    """A path the step left on its branch, linked on GitHub. Listed so a missing file's reader can
    correct the config; never served."""

    path: str
    github_url: str
    #: Lines added and removed; null in a record written before the counts were kept, or where
    #: the forge sent no diff.
    additions: int | None = None
    deletions: int | None = None


class InputOut(_Out):
    """One thing a run was given, by name and location; never its content. Only an `answer`
    carries `text`: the person's own words, as the event that sent them recorded them."""

    name: str
    kind: Literal[
        "file",
        "ticket_body",
        "ticket_comments",
        "pr_review_comments",
        "retry_briefing",
        "change_request",
        "redo_note",
        "answer",
    ]
    path: str | None = None
    url: str | None = None
    text: str | None = None
    at: datetime | None = None


class InputsOut(_Out):
    """A run's inputs (`GET /step-runs/{id}/inputs`): its step's declared inputs in order, then
    its rework note, then each answer sent to it."""

    step_run_id: int
    items: list[InputOut]


class OutputsOut(_Out):
    """A run's outputs (`GET /step-runs/{id}/outputs`): each declared file in the order its pinned
    config declares it. Empty for a step that declares none."""

    step_run_id: int
    entries: list[OutputEntryOut]
    #: The record reached GitHub's comparison limit, so a file may be missing from it.
    cut_off: bool = False
    #: Every path the record holds that is still on the branch, sorted.
    changed_files: list[ChangedFileOut] = Field(default_factory=list)


class PreviewOut(_Out):
    """A step run's preview (`events.previews`). Read by execution identity, never "the latest
    URL on the ticket". `urls` is empty when nothing is published — not yet, or withdrawn."""

    step_run_id: int
    urls: list[PreviewLinkOut]
    status: Literal["none", "starting", "ready", "failed", "stopping", "stopped"]
    #: Why it failed or stopped, from the loop or the sandbox: data, shown as text.
    reason: str | None = None
    #: Set when the organization's hours refused the start: starting again now does not help.
    code: Literal["no_hours", "no_plan"] | None = None
    #: The run's own sandbox serves this step's preview (`preview.services`, decision 54).
    served_by_runtime: bool = False
    #: Start is offered now: the sandbox is kept and nothing serves.
    startable: bool = False
    #: Why Start is not offered, for a runtime-served step where it is not.
    unavailable: str | None = None
    head_sha: str | None = None
    uncommitted: bool = False
    #: When it closes for idle unless someone keeps it; null while its run is live or nothing
    #: serves.
    stops_at: datetime | None = None
    #: A live session or an open session shares its sandbox: its server reaches only its own
    #: ports.
    beside_session: bool = False
    #: Its sandbox renewed at E2B's cap, and the loop is starting it again.
    renewing: bool = False
    #: Serving now, so Restart is offered.
    restartable: bool = False


class PreviewStartIn(BaseModel):
    """Start, or with `restart` relaunch a serving preview's services in place."""

    restart: bool = False


class TerminalIdleOut(_Out):
    """A session waiting at its prompt with its postconditions unmet."""

    reason: str
    since: datetime | None = None
    #: The agent's question: agent-written text, shown as text.
    question: str | None = None
    #: When the loop acts at the earliest if nobody answers. Typing into the terminal defers it,
    #: and a `retry` also waits for the step's CI to settle.
    parks_at: datetime | None = None
    #: What the loop does then: `park` for a person, or `retry`, ending the run to fail on its
    #: postconditions when nothing was asked and nobody worked with the session.
    at_deadline: Literal["park", "retry"] = "park"


class TerminalParkedOut(_Out):
    """Why a parked session stopped: `idle`, `exited` (its terminal was quit), `rollover`,
    `ceiling`, or `user` for a human's stop."""

    reason: str
    question: str | None = None
    #: The error the stretch's last turn ended in, and the postconditions still unmet when it went
    #: idle or its terminal was quit: data, shown as text.
    turn_error: str | None = None
    unmet: list[str] | None = None
    #: `unmet` in words, for a person; null for a park recorded before the words existed.
    needs: list[str] | None = None
    at: datetime


class InspectOut(_Out):
    """The run's open session (decision 57): `starting` while a request waits for the inspect
    pass, `failed` when that pass refused it or the start failed."""

    status: Literal["none", "starting", "open", "parked", "failed"]
    #: Why the open session parked or was refused, from the loop: a `worker.inspect.ViewClosed`
    #: code, or an older event's sentence.
    reason: str | None = None
    #: The parameters the code is worded with (`closed_by`, `limit_seconds`, `after_seconds`,
    #: `limit`, `resets_at`), as the park recorded them.
    reason_details: dict[str, str | int] = {}
    #: Open session is offered now.
    startable: bool = False
    #: Why Open session is not offered, when it is not and no session is starting or open.
    unavailable: str | None = None


class TerminalOut(_Out):
    """What the run's terminal offers (decision 57), by the rule the gateway admits by
    (`events.terminals`): a live session, an open session view, or neither."""

    step_run_id: int
    #: `FACTORIAL_TERMINAL__ENABLED`.
    enabled: bool
    #: The origin the browser dials the gateway on; empty for the API's own
    #: (`Settings.terminal_origin`).
    gateway_origin: str = ""
    kind: Literal["session", "inspect"] | None = None
    #: The gateway would accept a viewer now.
    attachable: bool
    #: Why it would not, as the gateway's close frame says it.
    why_not: str | None = None
    why_not_code: int | None = None
    #: Why a person cannot type into it, when the gateway would accept a viewer.
    read_only: str | None = None
    status: str
    idle: TerminalIdleOut | None = None
    parked: TerminalParkedOut | None = None
    #: Resume is offered: the parked session is the ticket's, and nothing holds it.
    resumable: bool = False
    #: A Resume was pressed and the loop has not answered it yet.
    resume_pending: bool = False
    inspect: InspectOut
    #: When the workspace is released unless the ticket exits first. Null while it is not kept,
    #: or while a run in it is live.
    kept_until: datetime | None = None
    #: The answer cannot change until someone acts: not attachable, no shell or Resume under way,
    #: and no live agent run a terminal could still appear for. A parked session counts as settled:
    #: a person releases it.
    settled: bool
    #: The earliest later run that works in this run's workspace, and its attempt number.
    continued_by: int | None = None
    continued_by_attempt: int | None = None


class TerminalTicketIn(BaseModel):
    #: Ignored: every connection attaches as a viewer and claims the writer seat. Accepted so a
    #: dashboard from before the seat can still ask for a ticket.
    mode: Literal["watch", "type"] | None = None


class TerminalTicketOut(BaseModel):
    """One handshake's credential (decision 57): sent as a subprotocol, never in the URL."""

    ticket: str
    expires_at: datetime


class PreviewIn(BaseModel):
    """What a producer publishes. Null withdraws the URL; validation is `check_preview_url`'s."""

    preview_url: str | None


class ChangeRequestIn(BaseModel):
    """Request changes on a step whose preview was reviewed. `idempotency_key` is chosen by the
    client once per form, so a resubmission — a retry after a lost answer, a double click —
    returns the first submission's outcome instead of recording a second request."""

    feedback: str = Field(min_length=1, max_length=8000)
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("feedback")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Feedback must not be blank.")
        return value


class ConflictFixIn(BaseModel):
    """Send a merging gate's pull request to its agent step to fix a conflict. The key is chosen
    once per press, as `ChangeRequestIn`'s is."""

    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class ResumeSessionIn(BaseModel):
    """Resume a parked session. `answer`, when given, is the resumed turn: the
    agent receives it as a human's words, framed as data (decision 26)."""

    answer: str | None = Field(default=None, max_length=8000)

    @field_validator("answer")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("The answer must not be blank. Omit it to resume with nothing typed.")
        return value


class CompletionIn(BaseModel):
    """Force complete: check the run's postconditions now (decision 78). `allow_unmet` asks to
    accept it over the failures in `seen_failures`, which the person read."""

    allow_unmet: bool = False
    seen_failures: list[Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list, max_length=50
    )


class ApproveIn(BaseModel):
    """Approve a run of a step that awaits review, at the commit the person looked at: refused
    once its branch has moved on."""

    head_sha: str = Field(min_length=1, max_length=64)


class ApprovalOut(_Out):
    approved_by: str
    at: datetime
    head_sha: str


class ReviewOut(_Out):
    """What Approve would approve: the step's branch and its head, the run's latest approval,
    whether Approve applies to the run at all (`offered`: current and waiting at its prompt), and
    `refusal`, why a press now is refused, None when it is accepted. `branch` and `head_sha` are
    None when a refusal short of the branch read is decided, and `pushed` is then False. A step
    that does not await review reads nothing else."""

    awaits_review: bool
    branch: str | None
    head_sha: str | None
    approval: ApprovalOut | None
    offered: bool
    refusal: str | None
    #: The run moved its step's branch from where it stood at spawn, or the branch exists and its
    #: spawn recorded no head for it. For the wording only: it never refuses a press, since a
    #: retry whose earlier attempt pushed everything is still approvable.
    pushed: bool


class RestartIn(BaseModel):
    """Restart a ticket on its lane's current process. `process_version_id` is the lane head the
    caller decided on, refused once the lane has moved; omitted, the head at the time.
    `allow_current_pin` restarts a ticket already on the head; the dashboard never sends it.
    `allow_merged` goes ahead although a pull request of the ticket's is already merged into a
    branch it does not own: the preview's `merged_outside`, which the dashboard asks about."""

    process_version_id: int | None = None
    allow_current_pin: bool = False
    allow_merged: bool = False


class ExitIn(BaseModel):
    """`close_issue` closes the issue as the ticket exits: the gate message's Close and exit
    (decision 79)."""

    close_issue: bool = False


class RedoIn(BaseModel):
    """Redo `target_step` and every step after it from a clean start (decision 76): the step
    `TicketDetail.redo_target` names. `note` is for the fresh agent, which receives it as data."""

    target_step: str = Field(min_length=1)
    note: str | None = Field(None, max_length=8000)

    @field_validator("note")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class ChangeRequestOut(RequestOut):
    """`RequestOut`, plus what became of this request by the time the woken pass landed:
    `accepted` (the gate rejected and the rework is starting), `refused` with the loop's
    `reason`, or `pending` when the pass has not reached it yet."""

    request_id: int
    outcome: Literal["pending", "accepted", "refused"]
    reason: str | None = None


class ConflictFixOut(RequestOut):
    """`RequestOut`, plus what became of a conflict-fix request by the time the woken pass
    landed: `accepted` (the gate sent the work back), `refused` with the loop's `reason`
    (`no_fix_step`, `no_pull_request`, `already_merged`, `forced`, `mergeable`, `newer_attempt`,
    `unsafe_branch`), or `pending`."""

    request_id: int
    outcome: Literal["pending", "accepted", "refused"]
    reason: str | None = None


class CompletionOut(RequestOut):
    """`RequestOut`, plus what became of a Force complete: `accepted`, `forced`, `refused` with the
    loop's `reason` and every false leaf in `failures`, or `pending`. `overridable` says a person
    may continue past the refusal, having read them."""

    request_id: int
    outcome: Literal["pending", "accepted", "forced", "refused"]
    reason: str | None
    failures: list[str]
    overridable: bool = False


class RefreshOut(_Out):
    """`POST /tickets/{id}/refresh`: 200 with `landed`, or 202 when the wait ran out first."""

    #: A pass that claimed the ticket after `requested_at` has released it, so `ticket` is what
    #: that pass left.
    landed: bool
    #: The database's clock when the request was made.
    requested_at: datetime
    ticket: TicketDetail


class FleetRefreshOut(_Out):
    """`POST /refresh`: always 202. Nothing marks when a fleet pass is done, so the page's own
    polling shows what it did."""

    #: The database's clock when the request was made.
    requested_at: datetime


class TicketProcessOut(_Out):
    """The config snapshot a ticket pinned at admission — what its process graph is drawn from.

    Carries the body, unlike `ProcessVersionOut`: a snapshot is large and the version list does
    not want it, but a single ticket's graph is exactly the case that does. `content` keeps
    `process.yaml`'s camelCase spelling and is not re-cased (module docstring).
    """

    ticket_id: int
    process_version_id: int
    #: Which lane this ticket runs, and the commit its config was read from — together, what
    #: identifies the steps below for the rest of this ticket's life.
    process_key: str
    source_commit_sha: str
    content: dict[str, Any]


class ActivityItemOut(_Out):
    """One comment or event of the ticket, as its tracker has it now (`adapters.ActivityItem`)."""

    kind: Literal["comment", "event"]
    id: str
    at: datetime
    actor: str | None = None
    is_bot: bool = False
    body: str | None = None
    event: str | None = None
    labels: list[str] = []
    detail: str | None = None


class IssueActivityOut(_Out):
    """`GET /tickets/{id}/issue/activity`: oldest first; `older` reads the items before these."""

    items: list[ActivityItemOut]
    older: str | None = None


class TicketIssueOut(_Out):
    """The ticket as its tracker has it right now — what the description modal shows.

    Read live per request at the ticket source's reference, never a stored copy: the ticket is
    the tracker's, the orchestrator only observes it, and a body cached at admission would be
    wrong exactly when someone edits the ticket to unblock it. `url` is the tracker's own link to
    it, so the client builds none.
    """

    ticket_id: int
    repo: str
    key: str
    title: str
    #: The issue body verbatim, markdown and all. Empty string for an issue with no description —
    #: GitHub's `null` is normalised away at the adapter boundary.
    body: str
    #: `open` or `closed`, as GitHub spells it. The ticket's own status is `TicketDetail.status`.
    state: str
    #: The ticket's page on its tracker.
    url: str
    #: Null where the tracker does not say.
    author: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    comment_count: int | None = None
    assignees: list[str] = []
    #: Sorted.
    labels: list[str] = []


class GatePullRequestOut(_Out):
    """The merge/pull request a waiting gate would act on right now, if any.

    Resolved live with the same head/base globs as `worker/gates._gate_step`, not from the
    `gate_waiting` event's frozen `pr_number`.
    """

    ticket_id: int
    number: int | None = None
    url: str | None = None
    head_ref: str | None = None
    base_ref: str | None = None
    #: CI on the head: `passing`, `failing`, `pending` or `none`; null when it could not be read.
    ci: Literal["passing", "failing", "pending", "none"] | None = None
    #: Logins whose approval holds for the current head, and whose latest review requests
    #: changes.
    approved_by: list[str] = []
    changes_requested_by: list[str] = []
    #: `closed` and not `merged` is a gate holding on a close (decision 79).
    state: str | None = None
    merged: bool | None = None


class TicketListItem(_Out):
    """One row of a project's ticket table (`events.read_models.TicketRow`)."""

    id: int
    external_key: str
    #: Null for a ticket admitted before the observer stored titles, and for one already `done`
    #: when it shipped — the table shows the issue number alone for those.
    title: str | None = None
    current_step: str
    status: str
    #: Status of the highest attempt at `current_step`, or null when it has none. `status` is
    #: coarser than what the row draws: `blocked` covers an interrupt, a dead-end rejection and an
    #: escalation alike, and only this tells them apart (`events.read_models._latest_run_status`).
    latest_run_status: str | None = None
    #: While that run is parked, why: `idle` (waiting on a human, decision 56), `user` (a human
    #: stopped it), `exited` (its terminal was quit), `rollover` or `ceiling`; null
    #: otherwise. See `events.read_models._park_reason`.
    park_reason: str | None = None
    owner_at_admission: str
    process_version_id: int
    #: The lane this ticket runs, badged on the row. Read from the pinned snapshot, so a ticket
    #: keeps the lane it entered however the project's default or its own labels change later.
    process_key: str
    attempts: int
    #: Attempt number at `current_step`, counted from the last restart; null before its first run
    #: there. Over 1 is a retry. The same figure `OverviewTicket.attempt` carries, so the Tickets
    #: page can file a ticket in the lane the board files it in.
    attempt: int | None = None
    #: The same three figures `StepRunOut` carries per attempt, summed over the ticket's. Zero
    #: rather than null for a ticket that has not run: nothing was spent, which is a figure.
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    #: See `ProjectSpendOut.cost_estimated`.
    cost_estimated: bool
    admitted_at: datetime
    closed_at: datetime | None = None
    #: See `TicketDetail.quarantined_at`.
    quarantined_at: datetime | None = None
    updated_at: datetime


class TicketListResponse(_Out):
    project_id: int
    #: Echoed back so a client that filtered can tell a filtered empty list from an empty project.
    status: str | None = None
    open_only: bool = False
    tickets: list[TicketListItem]


class TimelineEntryOut(_Out):
    #: The event's log id — total order, and the client's stable key for the entry.
    id: int
    type: str
    details: dict[str, Any]
    created_at: datetime


class ToolCallOut(_Out):
    tool: str
    target: str | None = None
    #: `None` while the call is still outstanding — a live run's last call has no result yet.
    ok: bool | None = None
    result: str | None = None
    #: `AskUserQuestion` only — see `api.activity` on its closed extractor.
    question: str | None = None
    answer: str | None = None


class ActivityTurnOut(_Out):
    index: int
    #: Free-form model output, unlike tool fields — see `api.activity` on what that costs.
    text: list[str] = []
    thinking: list[str] = []
    tools: list[ToolCallOut] = []


class RunActivityResponse(_Out):
    step_run_id: int
    runtime_run_id: str
    turns: list[ActivityTurnOut]
    milestones: list[str] = []
    outcome: str | None = None
    cost_usd: float | None = None
    truncated: bool


class TimelineResponse(_Out):
    ticket_id: int
    entries: list[TimelineEntryOut]
