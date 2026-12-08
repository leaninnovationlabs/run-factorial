"""`process.yaml`: inputs, outcomes, steps and gates, and the graph checks."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import timedelta
from fnmatch import fnmatchcase
from typing import Annotated, Any, Final, Literal, Self, get_args

from pydantic import Discriminator, Field, Tag, field_validator, model_serializer, model_validator

from orchestrator.config.conditions import (
    REVIEW_PREDICATE,
    AllOf,
    AnyOf,
    Condition,
    Not,
    awaits_review,
)
from orchestrator.config.models.common import SECRET_REF, Duration, SpecVersion, _Base, _CamelBase
from orchestrator.config.templates import KNOWN_PLACEHOLDERS, expand, globbed, placeholders
from runtime.contract import CONTROL_PLANE_PORT

# --------------------------------------------------------------------------- inputs

BareInputSource = Literal["ticket_body", "ticket_comments", "pr_review_comments"]

#: The closed set of bare `inputs:` names; anything else must be a `{file: ...}` mapping.
BARE_INPUT_SOURCES: Final[frozenset[str]] = frozenset(get_args(BareInputSource))


class SourceInput(_Base):
    """A named input, written bare in YAML: `- ticket_body`."""

    source: BareInputSource

    @model_validator(mode="before")
    @classmethod
    def _from_scalar(cls, value: Any) -> Any:
        return {"source": value} if isinstance(value, str) else value

    @model_serializer
    def _to_scalar(self) -> str:
        return self.source


class FileInput(_CamelBase):
    """A file input: `- file: "specs/{ticket}-*/spec.md"` (globs, because of `{slug}`)."""

    file: str


def _input_tag(value: Any) -> str | None:
    if isinstance(value, str | SourceInput):
        return "source"
    if isinstance(value, FileInput):
        return "file"
    if isinstance(value, Mapping):
        if "file" in value:
            return "file"
        if "source" in value:
            return "source"
    return None


InputRef = Annotated[
    Annotated[SourceInput, Tag("source")] | Annotated[FileInput, Tag("file")],
    Discriminator(_input_tag),
]


# -------------------------------------------------------------------------- outcomes


class Outcome(_CamelBase):
    """The shared outcome block: how a transition is projected onto the ticket.

    Used by `onSuccess`, `onFailure.escalate`, `gate.waiting`, `gate.onApprove`, `gate.onReject`
    and `terminal.actions`. `assign` replaces the issue's assignees rather than adding to them
    (design.md §4); the orchestrator implements that, this model only carries it.
    """

    ticket_label: str | None = None
    comment: str | None = None
    assign: tuple[str, ...] | None = None


class Retry(_CamelBase):
    max_attempts: int = Field(ge=1)
    backoff: Duration


class OnFailure(_CamelBase):
    escalate: Outcome


class Defaults(_CamelBase):
    """Applied to agent steps (all three), action steps (`retry`/`onFailure`), and check steps
    (all three); a step may override any of them."""

    timeout: Duration | None = None
    retry: Retry | None = None
    on_failure: OnFailure | None = None


class Policy(_CamelBase):
    """What this process expects of the repository it runs in.

    Distinct from `defaults`, which configures how steps RUN. Policy describes the repository's
    shape, which the orchestrator observes and reports but does not impose.

    A NOTE ON WHERE THIS LIVES, so it is not "fixed" later. `.factorial/` sits in the repo agents
    write to, so anything here is editable by an agent — the inverse of §7.5's rule that a repo
    file selects and operator state permits. That is why `required` reports and never gates:
    enforcement an agent could switch off is worse than none, because it looks like a control.
    The real enforcement is branch protection itself plus the App holding no bypass, and neither
    is reachable from this file. Making `required` blocking would move a real control into a
    place an agent can edit; it would not add one.
    """

    #: `required` — the process expects the profile in `BranchProtection.shortfalls()`; a repo
    #: that does not meet it is reported in red. `advisory` (the default) reports a shortfall as
    #: a warning. `ignored` drops the row entirely, for a repo where protection is deliberately
    #: not used. None of the three gate activation or admission.
    #:
    #: `ignored`, NOT `off`: YAML 1.1 reads a bare `off` as the boolean false, so the most
    #: natural spelling for this value would never reach the model as a string. `_reject_bool`
    #: below says so rather than letting the reader debug a `False` they did not write.
    branch_protection: Literal["required", "advisory", "ignored"] = "advisory"

    @field_validator("branch_protection", mode="before")
    @classmethod
    def _reject_bool(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(
                "branchProtection was read as a boolean. YAML treats a bare off/on/yes/no as "
                "true or false, so quote the value or use one of: required, advisory, ignored."
            )
        return value


# ----------------------------------------------------------------------------- steps


class Workspace(_CamelBase):
    repo: str
    base: str
    branch: str

    @model_validator(mode="after")
    def _check_repo_shape(self) -> Self:
        """Reject a literal `repo` that is not `owner/name`, at parse time.

        Otherwise it fails deep inside a spawn as a bare `ValueError` from
        `github.errors.split_repo` — a type the worker's `_PERMANENT_CONFIG_ERRORS` does not name,
        so the run rolls back and retries invisibly. A templated value is left alone (what it
        expands to is unknown here) and so keeps that residual. The check mirrors `split_repo`
        exactly, to neither reject nor accept what the runtime would treat differently.
        """
        if placeholders(self.repo):
            return self
        owner, _, name = self.repo.partition("/")
        if not owner or not name:
            raise ValueError(
                f"workspace.repo {self.repo!r} must be 'owner/name' (or a template like "
                "'{repo}'). Without the slash, Factorial cannot mint a token scoped to that "
                "repository."
            )
        return self


#: The E2B session cap (1h) less the adapter's 5m margin: a preview must be parked before E2B's
#: own timeout kills its sandbox (tech-stack decision 54).
MAX_PREVIEW_AWAKE: Final = timedelta(minutes=55)
#: Names the preview's own processes need, which a declared `env` must not replace.
_RESERVED_PREVIEW_ENV: Final = frozenset({"PORT", "HOME", "USER", "PATH", "LANG"})
_ENV_NAME: Final = re.compile(r"[A-Z_][A-Z0-9_]*")
_DEFAULT_STOP_AFTER: Final = timedelta(minutes=30)


class ReadyCheck(_CamelBase):
    """When a service counts as serving: an HTTP answer below 500 on `path`, on 127.0.0.1."""

    path: str = "/"
    timeout: Duration = timedelta(seconds=120)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.path.startswith("/"):
            raise ValueError(f"ready.path {self.path!r} must start with /.")
        if len(self.path) > 256 or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in self.path):
            raise ValueError("ready.path must be at most 256 characters, with no whitespace.")
        if not timedelta(seconds=1) <= self.timeout <= timedelta(minutes=30):
            raise ValueError("ready.timeout must be from 1s to 30m.")
        return self


class PreviewService(_CamelBase):
    """One process the run's sandbox serves: `command` runs as the preview's own uid in the
    checkout, with `PORT` set to `port`."""

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    command: str = Field(min_length=1, max_length=4096)
    port: int = Field(ge=1024, le=65535)
    ready: ReadyCheck = Field(default_factory=ReadyCheck)

    @field_validator("port")
    @classmethod
    def _not_the_control_plane(cls, value: int) -> int:
        if value == CONTROL_PLANE_PORT:
            raise ValueError(f"Port {value} is reserved for the sandbox's control plane.")
        return value


#: Valid characters in a preview path (and a retired page branch) after placeholders are removed.
#: A path reaches the agent's first turn and a GitHub URL as written, so stray braces are refused
#: by stripping in one pass; leading dashes and trailing slashes are refused explicitly.
_PAGE_TEXT: Final = re.compile(r"[A-Za-z0-9._/-]*")
_PAGE_PLACEHOLDERS: Final = frozenset({"ticket", "slug"})


def _check_ref_text(key: str, value: str, *, pattern: bool = False) -> None:
    """A branch or path a preview names: `{ticket}` and `{slug}` only, and safe characters, `*`
    too when it may be a `pattern`. `key` names the field in the message."""
    # Before the character check, so {repo} is named rather than reported as stray braces.
    if unknown := sorted(set(placeholders(value)) - _PAGE_PLACEHOLDERS):
        named = ", ".join(f"{{{name}}}" for name in unknown)
        raise ValueError(f"{key} may use only {{ticket}} and {{slug}}, not {named}.")
    text = re.sub(r"\{(?:ticket|slug)\}", "", value)
    if not _PAGE_TEXT.fullmatch(text.replace("*", "") if pattern else text):
        allowed = "'.', '_', '-', '/', '*'" if pattern else "'.', '_', '-', '/'"
        raise ValueError(
            f"{key} {value!r} may hold only letters, digits, {allowed} and placeholders."
        )
    if any(segment.startswith("-") for segment in value.split("/")):
        raise ValueError(f"{key} {value!r} must not have a segment starting with '-'.")
    if any("**" in segment and segment != "**" for segment in value.split("/")):
        raise ValueError(
            f'{key} {value!r} has "**" inside a segment. "**" must be a whole segment, '
            'as in "docs/**/*.md".'
        )


def _check_repo_path(key: str, value: str, *, pattern: bool = False) -> None:
    """`_check_ref_text`, and relative inside the repository."""
    _check_ref_text(key, value, pattern=pattern)
    parts = value.split("/")
    if value.startswith("/") or ".." in parts or "" in parts:
        raise ValueError(f"{key} {value!r} must be a relative path inside the repository.")
    # GitHub's paths never hold one, so a declared file with one would never match.
    if pattern and "." in parts:
        raise ValueError(
            f'{key} {value!r} must not have a "." segment. Write it from the repository\'s root.'
        )


class PreviewPage(_CamelBase):
    """`preview.page`, retired: a summary pushed to a branch of its own. The summary is a declared
    file now (`preview.files`, tech-stack decision 71). It still parses, because pinned snapshots
    carry it, and keeps the shape it always had, so no file that was valid becomes invalid;
    nothing reads it, and `config/lint.py` warns a config that still says it."""

    branch: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _check(self) -> Self:
        # Two tickets sharing a page branch would show each other's page.
        if "{ticket}" not in self.branch:
            raise ValueError("preview.page.branch must contain {ticket}.")
        _check_ref_text("preview.page.branch", self.branch)
        if self.branch.endswith("/"):
            raise ValueError(f"preview.page.branch {self.branch!r} must not end in '/'.")
        _check_repo_path("preview.page.path", self.path)
        return self


class PreviewFile(_CamelBase):
    """One of `preview.files`: a file the step is expected to produce on its own branch, shown in
    its Preview section and served inert by the API (tech-stack decisions 58 and 71), a summary
    as much as a spec. Display only: a file the step did not produce shows as missing and blocks
    nothing; `file_exists` in the postconditions is what requires one. What the file holds is
    the agent's instructions' to say: its run is told only the path, the label and how the file
    is served.

    A path with `*` is a pattern, under standard glob rules (`predicates/globs.py`): it shows each
    matching file the step changed, and its label, which it must have, names the set."""

    path: str = Field(min_length=1, max_length=1024)
    label: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_repo_path("preview.files.path", self.path, pattern=True)
        if self.is_pattern and self.label is None:
            raise ValueError(f"preview.files.path {self.path!r} is a pattern, so it needs a label.")
        return self

    @property
    def is_pattern(self) -> bool:
        return "*" in self.path

    @property
    def display_label(self) -> str:
        """The tab's name, and the name the step's agent is told: the file name when unlabelled."""
        return self.label or self.path.rsplit("/", 1)[-1]


class Preview(_CamelBase):
    """`preview:` — a URL for each run of this step, shown beside the run's activity. The URL is
    informational: its absence never blocks the step or changes whether it succeeded.

    With `services`, the run's own sandbox serves the preview (tech-stack decision 54), and
    `setup`, `env` and `stopAfter` configure it. Without, a producer outside the orchestrator
    publishes the URL. With `files`, the API serves files the step's agent commits on its own
    branch (tech-stack decisions 58 and 71). `reviewGate` is retired: Request changes is offered
    at every gate whose `onReject` reruns an agent step (`ProcessConfig.rerun_agent_step`). It
    still parses, because pinned snapshots carry it, and `_check_graph` still holds it to the
    shape it always had, so no file that was valid becomes invalid; nothing reads it. `page` is
    retired the same way (`PreviewPage`).
    """

    enabled: bool = True
    review_gate: str | None = None
    setup: tuple[str, ...] = ()
    services: tuple[PreviewService, ...] = ()
    #: May reference `{secrets.KEY}`. The values reach agent-written code: preview-only values.
    env: dict[str, str] = Field(default_factory=dict)
    stop_after: Duration = _DEFAULT_STOP_AFTER
    page: PreviewPage | None = None
    files: tuple[PreviewFile, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.page is not None and self.services:
            raise ValueError(
                "preview.page and preview.services cannot be combined, because a run frames "
                "one preview."
            )
        paths = [declared.path for declared in self.files]
        if len(set(paths)) != len(paths):
            raise ValueError("preview.files paths repeat.")
        if not self.services:
            # By value, not by presence: a pinned snapshot dumps the default back out.
            if self.setup or self.env or self.stop_after != _DEFAULT_STOP_AFTER:
                raise ValueError("preview.setup, env and stopAfter need services.")
            return self
        names = [service.name for service in self.services]
        if len(set(names)) != len(names):
            raise ValueError("Preview service names repeat.")
        ports = [service.port for service in self.services]
        if len(set(ports)) != len(ports):
            raise ValueError("Preview service ports repeat.")
        for key in self.env:
            if not _ENV_NAME.fullmatch(key):
                raise ValueError(f"preview.env name {key!r} is not an environment variable name.")
            if key in _RESERVED_PREVIEW_ENV:
                raise ValueError(f"preview.env name {key!r} is reserved.")
        referenced = {ref for value in self.env.values() for ref in SECRET_REF.findall(value)}
        if unsafe := sorted(ref for ref in referenced if not ref.startswith("PREVIEW_")):
            # The values land in plain text in agent-written code on a public sandbox (design.md
            # §7.10). The name makes "preview-only" something an operator chose when storing it.
            raise ValueError(
                f"preview.env may reference only PREVIEW_ secrets, not {', '.join(unsafe)}."
            )
        if not timedelta(minutes=1) <= self.stop_after <= MAX_PREVIEW_AWAKE:
            raise ValueError("preview.stopAfter must be from 1m to 55m.")
        return self

    @property
    def served_by_runtime(self) -> bool:
        return bool(self.services)

    @property
    def only_a_retired_page(self) -> bool:
        """A block pinned with a retired `page` and nothing else to show. It never waited for an
        outside URL, so it is no preview at all rather than one that waits for ever."""
        return self.page is not None and not self.files and not self.services


class AgentStep(_CamelBase):
    name: str = Field(min_length=1)
    kind: Literal["agent"]
    description: str | None = None
    agent: str = Field(min_length=1)
    next: str = Field(min_length=1)
    workspace: Workspace
    preconditions: Condition | None = None
    inputs: tuple[InputRef, ...] = ()
    #: Applied when an attempt actually SPAWNS (preconditions held, the row won its race, the
    #: adapter accepted) — the issue otherwise learns nothing until the run ends. Fires once per
    #: attempt, so a retry announces itself; gets `{step}` and `{attempt}` beyond the tick's own
    #: values.
    on_start: Outcome | None = None
    postconditions: Condition | None = None
    on_success: Outcome | None = None
    # Per-step overrides of `defaults`; unset means "inherit".
    timeout: Duration | None = None
    retry: Retry | None = None
    on_failure: OnFailure | None = None
    preview: Preview | None = None


#: The closed set of registered action names (design.md §4). Declaration only —
#: `orchestrator.actions` implements them and its registry asserts at import that the two tables
#: agree, so a config naming an unregistered action fails at parse time rather than at dispatch.
ACTION_NAMES: Final[frozenset[str]] = frozenset({"fix_the_contract"})


class ActionStep(_CamelBase):
    """`kind: action` — dispatched to a registered action, not an agent or a human gate.

    No `workspace`/`agent`/`inputs`: an action has no container and no prompt, so it cannot fill
    `RunSpec`'s required `prompts`/`model` fields and never goes through `RuntimeAdapter`.
    """

    name: str = Field(min_length=1)
    kind: Literal["action"]
    description: str | None = None
    action: str = Field(min_length=1)
    next: str = Field(min_length=1)
    on_success: Outcome | None = None
    # Per-step overrides of `defaults`; unset means "inherit", the same convention `AgentStep`
    # uses so `worker.tick_context` handles either kind identically.
    retry: Retry | None = None
    on_failure: OnFailure | None = None
    preview: Preview | None = None

    @model_validator(mode="after")
    def _check_registry(self) -> Self:
        if self.action not in ACTION_NAMES:
            raise ValueError(
                f"Unknown action {self.action!r}. Allowed actions: "
                f"{', '.join(sorted(ACTION_NAMES))}."
            )
        return self


#: A repository role whose holders may decide a gate without being named. Each role includes
#: the ones above it, so `write` also admits maintainers and admins (design.md §7.12).
ApproverPermission = Literal["write", "maintain", "admin"]


class PrRef(_CamelBase):
    head: str
    base: str


class GateApprove(Outcome):
    """`gate.onApprove` — an outcome plus the one action a gate may take itself."""

    merge: bool = False


class GateReject(Outcome):
    """`gate.onReject` — an outcome plus the loop back to a rework step."""

    rerun_step: str = Field(min_length=1)
    inputs: tuple[InputRef, ...] = ()


class GateConflict(Outcome):
    """`gate.onConflict` — the agent step that fixes a pull request the gate cannot merge because
    it conflicts with its target branch. Adds no graph edge: the gate acts on it, the graph
    does not."""

    rerun_step: str = Field(min_length=1)


class Gate(_CamelBase):
    """Every gate control lives here: what is gated, and what happens (design.md §4)."""

    #: `merge` advances on any merge of the pick and ignores approvals, for a token project
    #: whose one person cannot approve their own PR (tech-stack decision 98).
    type: Literal["pr_approval", "merge"]
    pr: PrRef
    approvers: tuple[str, ...] = ()
    #: Unset in every snapshot pinned before the key existed, which keeps their meaning. Once set,
    #: an empty `approvers` no longer means "anyone".
    approver_permission: ApproverPermission | None = None
    waiting: Outcome | None = None
    on_approve: GateApprove
    on_reject: GateReject | None = None
    on_conflict: GateConflict | None = None


class GateStep(_CamelBase):
    name: str = Field(min_length=1)
    kind: Literal["human_gate"]
    description: str | None = None
    next: str = Field(min_length=1)
    gate: Gate


class CheckStep(_CamelBase):
    """`kind: check` — completes when its conditions hold on observed state.

    No agent, no action, no human: the step IS its acceptance gate. Exists for work the
    orchestrator can only watch — CI finishing on a pull request — where an agent step would
    spend a container run on waiting and an action has nothing to do. Waiting is attempt-free
    (the same wait-not-fail semantics as agent preconditions); only `timeout` consumes an
    attempt, feeding the ordinary retry/escalate ladder, because a predicate like `ci_green`
    cannot tell "red" from "still running" and only time can.
    """

    name: str = Field(min_length=1)
    kind: Literal["check"]
    description: str | None = None
    next: str = Field(min_length=1)
    conditions: Condition
    #: The PR this step is about, for `{pr_url}` in `onSuccess` — the same shape and matcher
    #: semantics as `gate.pr`. Optional: a check step not about a PR renders no `{pr_url}`.
    pr: PrRef | None = None
    on_success: Outcome | None = None
    # Per-step overrides of `defaults`; unset means "inherit", as on the other kinds.
    timeout: Duration | None = None
    retry: Retry | None = None
    on_failure: OnFailure | None = None
    preview: Preview | None = None


Step = Annotated[AgentStep | GateStep | ActionStep | CheckStep, Field(discriminator="kind")]
STEP_KINDS: Final[tuple[str, ...]] = tuple(
    get_args(m.model_fields["kind"].annotation)[0]
    for m in (AgentStep, GateStep, ActionStep, CheckStep)
)


# --------------------------------------------------------------------------- process

#: A runtime row's slug: what a YAML author can type unquoted and a URL path can carry unescaped.
#: The registry (`factorial.runtimes.SLUG_RE`) and the process builder read this one.
RUNTIME_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class Entry(_CamelBase):
    """Admission: which tickets enter, and at which step."""

    when: Condition
    step: str = Field(min_length=1)


class TerminalActions(Outcome):
    close_ticket: bool = False


class Terminal(_CamelBase):
    step: str = Field(min_length=1)
    actions: TerminalActions = TerminalActions()


#: A path into a config file's YAML: keys, and list indexes, in order.
ConfigLoc = tuple[str | int, ...]


class GraphProblems(ValueError):
    """`ProcessConfig._check_graph`'s problems, each with the path to what it is about.

    Pydantic keeps a validator's exception in the error's `ctx`, which is how the loader gives
    each problem its own place in the file. The text is the one run of sentences the check has
    always raised.
    """

    def __init__(self, problems: Sequence[tuple[ConfigLoc, str]]) -> None:
        self.problems = tuple(problems)
        super().__init__(" ".join(message for _, message in self.problems))


class ProcessConfig(_CamelBase):
    """A parsed process file. A ticket pins one snapshot at admission and keeps it until done;
    the snapshot is identified by the commit it was read from, never by a number in the file."""

    spec_version: SpecVersion
    kind: Literal["Process"]
    name: str = Field(min_length=1)
    #: Accepted and never read. A process is identified by the commit it was synced from, so an
    #: integer an author maintained by hand decided nothing and could disagree with the sha. The
    #: FIELD has to stay declared: `extra="forbid"` plus a snapshot that still carries `version:`
    #: would fail to re-parse on every tick and quarantine the ticket (decision 31).
    version: int | None = None
    description: str | None = None
    roles: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    defaults: Defaults = Defaults()
    #: Absent means `advisory`, which is exactly the behaviour that existed before this field
    #: did — silence must not become stricter, or adding it would change what every
    #: already-pinned process version means.
    policy: Policy = Policy()
    #: The operator-defined Runtime this process runs on, by slug (design.md §7.5's shape:
    #: this file selects, the registry row in Postgres defines). Absent means the deployment
    #: default, so every snapshot pinned before the field existed keeps its meaning.
    runtime: str | None = None
    #: Inlined into every string under entry, steps and terminal at parse time, so nothing
    #: downstream (slug resolution, lint, predicates) ever sees a `{var}`. Built-ins stay literal.
    #: Never in a snapshot: an older build refuses the key, and rollback quarantines (decision 31).
    vars: dict[str, str] = Field(default_factory=dict, exclude=True)
    entry: Entry
    steps: tuple[Step, ...] = Field(min_length=1)
    terminal: Terminal

    @model_validator(mode="before")
    @classmethod
    def _inline_vars(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not data.get("vars"):
            return data
        declared = data["vars"]
        if not isinstance(declared, dict):
            return data
        for name, value in declared.items():
            if not isinstance(name, str) or not name.isidentifier():
                raise ValueError(f"vars: {name!r} is not a name. Use letters, digits and _.")
            if name in KNOWN_PLACEHOLDERS or name == "roles":
                raise ValueError(
                    f"vars: {name!r} is a placeholder Factorial supplies. Choose another name."
                )
            if not isinstance(value, str):
                continue
            nested = [p for p in placeholders(value) if p in declared]
            if nested:
                raise ValueError(
                    f"vars.{name} uses {{{nested[0]}}}. A var cannot reference another var; "
                    "write its value in full."
                )
        values = {k: v for k, v in declared.items() if isinstance(v, str)}

        def inline(node: Any) -> Any:
            if isinstance(node, str):
                return expand(node, values)
            if isinstance(node, dict):
                return {k: inline(v) for k, v in node.items()}
            if isinstance(node, list | tuple):
                return [inline(v) for v in node]
            return node

        return {
            **data,
            **{key: inline(data[key]) for key in ("entry", "steps", "terminal") if key in data},
            # Inlined, they are spent; only a value the field refuses stays, to be refused.
            "vars": {k: v for k, v in declared.items() if k not in values},
        }

    @property
    def step_names(self) -> tuple[str, ...]:
        return tuple(step.name for step in self.steps)

    def find_step(self, name: str | None) -> AgentStep | GateStep | ActionStep | CheckStep | None:
        return next((step for step in self.steps if step.name == name), None)

    def rerun_agent_step(self, gate_name: str | None) -> AgentStep | None:
        """The agent step a rejection at `gate_name` sends work back to: its
        `onReject.rerunStep`, when an agent runs it. What a dashboard change request at that gate
        reruns (design.md §7.8). None for a step that is not a gate, a gate with no `onReject`,
        or one whose rerun step no agent runs."""
        gate = self.find_step(gate_name)
        if not isinstance(gate, GateStep) or gate.gate.on_reject is None:
            return None
        target = self.find_step(gate.gate.on_reject.rerun_step)
        return target if isinstance(target, AgentStep) else None

    def conflict_fix_step(self, gate_name: str) -> AgentStep | None:
        """The agent step that fixes a conflicting pull request at `gate_name`: the gate's
        `onConflict.rerunStep`, else its `onReject.rerunStep`, else the `onReject.rerunStep` of
        the nearest earlier gate, each only when an agent runs it. A gate that merges often has
        no `onReject` of its own, while the work it merges came from an earlier step."""
        index = next((i for i, s in enumerate(self.steps) if s.name == gate_name), None)
        if index is None or not isinstance(self.steps[index], GateStep):
            return None
        gate = self.steps[index]
        assert isinstance(gate, GateStep)
        if gate.gate.on_conflict is not None:
            target = self.find_step(gate.gate.on_conflict.rerun_step)
            return target if isinstance(target, AgentStep) else None
        for step in (gate, *reversed(self.steps[:index])):
            if isinstance(step, GateStep) and step.gate.on_reject is not None:
                target = self.find_step(step.gate.on_reject.rerun_step)
                if isinstance(target, AgentStep):
                    return target
        return None

    def step(self, name: str) -> AgentStep | GateStep | ActionStep | CheckStep:
        found = self.find_step(name)
        if found is None:
            raise KeyError(name)
        return found

    @field_validator("runtime")
    @classmethod
    def _check_runtime_slug(cls, value: str | None) -> str | None:
        if value is not None and not RUNTIME_SLUG_RE.match(value):
            raise ValueError(
                f"Runtime {value!r} is not a slug. Use lowercase letters, digits and dashes, "
                "starting with a letter or digit, at most 63 characters."
            )
        return value

    @model_validator(mode="after")
    def _check_graph(self) -> Self:
        """Every pointer resolves, names are unique, and the terminal step is reachable."""
        by_name, problems = _step_index_problems(self.steps, self.terminal.step, self.entry.step)
        targets = set(by_name) | {self.terminal.step}

        problems.extend(_review_placement_problems(self.entry.when, self.steps))

        for index, step in enumerate(self.steps):
            problems.extend(_step_problems(index, step, by_name, targets))

        if not problems:
            problems.extend(
                _reachability_problems(by_name, self.entry.step, self.terminal.step, self.steps)
            )

        if problems:
            raise GraphProblems(problems)
        return self


def _step_index_problems(
    steps: tuple[AgentStep | GateStep | ActionStep | CheckStep, ...],
    terminal_step: str,
    entry_step: str,
) -> tuple[dict[str, AgentStep | GateStep | ActionStep | CheckStep], list[tuple[ConfigLoc, str]]]:
    problems: list[tuple[ConfigLoc, str]] = []
    by_name: dict[str, AgentStep | GateStep | ActionStep | CheckStep] = {}
    for index, step in enumerate(steps):
        if step.name in by_name:
            problems.append((("steps", index, "name"), f"Duplicate step name {step.name!r}."))
        by_name[step.name] = step

    if terminal_step in by_name:
        problems.append(
            (
                ("terminal", "step"),
                f"Terminal step {terminal_step!r} also appears in steps[]. The terminal "
                "step is virtual and must have its own name.",
            )
        )

    if entry_step not in by_name:
        problems.append((("entry", "step"), f"entry.step {entry_step!r} is not a step."))
    return by_name, problems


def _step_problems(
    index: int,
    step: AgentStep | GateStep | ActionStep | CheckStep,
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep],
    targets: set[str],
) -> list[tuple[ConfigLoc, str]]:
    at: ConfigLoc = ("steps", index)
    problems: list[tuple[ConfigLoc, str]] = []
    if step.next not in targets:
        problems.append(((*at, "next"), f"Step {step.name!r}: next {step.next!r} is not a step."))
    if isinstance(step, GateStep):
        problems.extend(_gate_problems(at, step, by_name))
    problems.extend(_preview_problems(at, step, by_name))
    return problems


def _gate_problems(
    at: ConfigLoc,
    step: GateStep,
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep],
) -> list[tuple[ConfigLoc, str]]:
    problems: list[tuple[ConfigLoc, str]] = []
    if step.gate.on_reject is not None:
        rerun = step.gate.on_reject.rerun_step
        if rerun not in by_name:
            problems.append(
                (
                    (*at, "gate", "onReject", "rerunStep"),
                    f"Step {step.name!r}: gate.onReject.rerunStep {rerun!r} is not a step.",
                )
            )
    if step.gate.type == "merge":
        if step.gate.on_approve.merge:
            problems.append(
                (
                    (*at, "gate", "onApprove", "merge"),
                    f"Step {step.name!r}: a gate of type: merge cannot set "
                    "gate.onApprove.merge: true. A person merges the pull request.",
                )
            )
        if step.gate.on_conflict is not None:
            problems.append(
                (
                    (*at, "gate", "onConflict"),
                    f"Step {step.name!r}: a gate of type: merge cannot set "
                    "gate.onConflict. The gate makes no merge to conflict.",
                )
            )
    elif step.gate.on_conflict is not None:
        conflict = step.gate.on_conflict.rerun_step
        if not step.gate.on_approve.merge:
            problems.append(
                (
                    (*at, "gate", "onConflict"),
                    f"Step {step.name!r}: gate.onConflict needs gate.onApprove.merge: "
                    "true. A gate that does not merge has no merge to conflict.",
                )
            )
        if not isinstance(by_name.get(conflict), AgentStep):
            problems.append(
                (
                    (*at, "gate", "onConflict", "rerunStep"),
                    f"Step {step.name!r}: gate.onConflict.rerunStep {conflict!r} is not "
                    "an agent step.",
                )
            )
    return problems


def _preview_problems(
    at: ConfigLoc,
    step: AgentStep | GateStep | ActionStep | CheckStep,
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep],
) -> list[tuple[ConfigLoc, str]]:
    problems: list[tuple[ConfigLoc, str]] = []
    preview = None if isinstance(step, GateStep) else step.preview
    if preview is not None and preview.review_gate is not None:
        problems.extend(
            ((*at, "preview", "reviewGate"), problem)
            for problem in _review_gate_problems(step.name, preview.review_gate, by_name)
        )
    if preview is not None and preview.services and not isinstance(step, AgentStep):
        problems.append(
            (
                (*at, "preview", "services"),
                f"Step {step.name!r}: preview.services needs an agent step. An action or "
                "check step has no sandbox to serve from.",
            )
        )
    if preview is not None and preview.page is not None:
        if not isinstance(step, AgentStep):
            problems.append(
                (
                    (*at, "preview", "page"),
                    f"Step {step.name!r}: preview.page needs an agent step, because only "
                    "an agent pushes a page.",
                )
            )
        elif preview.page.branch == step.workspace.base:
            problems.append(
                (
                    (*at, "preview", "page", "branch"),
                    f"Step {step.name!r}: preview.page.branch must not be workspace.base "
                    f"{step.workspace.base!r}. A page never goes to the branch that work "
                    "merges into.",
                )
            )
        elif preview.page.branch == step.workspace.branch:
            problems.append(
                (
                    (*at, "preview", "page", "branch"),
                    f"Step {step.name!r}: preview.page.branch {preview.page.branch!r} is "
                    "the step's own workspace.branch. A page lives on a branch of its own "
                    "and never merges.",
                )
            )
        else:
            problems.extend(
                ((*at, "preview", "page", "branch"), problem)
                for problem in _page_branch_overlaps(step, preview.page.branch, by_name)
            )
    if preview is not None and preview.files:
        if not isinstance(step, AgentStep):
            problems.append(
                (
                    (*at, "preview", "files"),
                    f"Step {step.name!r}: preview.files needs an agent step, because only "
                    "an agent run's branch is read.",
                )
            )
        elif "{ticket}" not in step.workspace.branch:
            problems.append(
                (
                    (*at, "workspace", "branch"),
                    f"Step {step.name!r}: preview.files needs {{ticket}} in "
                    "workspace.branch. Without it, the branch could be another ticket's.",
                )
            )
    return problems


def _reachability_problems(
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep],
    entry_step: str,
    terminal_step: str,
    steps: tuple[AgentStep | GateStep | ActionStep | CheckStep, ...],
) -> list[tuple[ConfigLoc, str]]:
    problems: list[tuple[ConfigLoc, str]] = []
    reached = _reachable(by_name, entry_step)
    if terminal_step not in reached:
        problems.append(
            (
                ("terminal", "step"),
                f"Terminal step {terminal_step!r} is unreachable from entry step "
                f"{entry_step!r}.",
            )
        )
    orphans = sorted(set(by_name) - reached)
    if orphans:
        first = next(i for i, step in enumerate(steps) if step.name == orphans[0])
        problems.append(
            (
                ("steps", first),
                f"Step(s) {', '.join(repr(n) for n in orphans)} are unreachable from "
                f"entry step {entry_step!r}.",
            )
        )
    return problems


def _review_placement_problems(
    entry_when: Condition, steps: tuple[AgentStep | GateStep | ActionStep | CheckStep, ...]
) -> list[tuple[ConfigLoc, str]]:
    """`request_approval()` is fed its approval only when an agent step's run is accepted, so
    anywhere else it reads false for ever, and under `not` an approval would fail the run."""
    places: list[tuple[ConfigLoc, str]] = []
    if awaits_review(entry_when):
        places.append((("entry", "when"), "entry.when"))
    for index, step in enumerate(steps):
        field: str | None = None
        if isinstance(step, AgentStep):
            if awaits_review(step.preconditions):
                field = "preconditions"
            elif _negates_review(step.postconditions):
                field = "postconditions"
        elif isinstance(step, CheckStep) and awaits_review(step.conditions):
            field = "conditions"
        if field is not None:
            places.append((("steps", index, field), f"Step {step.name!r}"))
    return [
        (
            loc,
            f"{where}: {REVIEW_PREDICATE}() may appear only in an agent step's postconditions, "
            "and never under not.",
        )
        for loc, where in places
    ]


def _negates_review(condition: Condition | None) -> bool:
    match condition:
        case Not():
            return awaits_review(condition.not_)
        case AllOf():
            return any(_negates_review(child) for child in condition.all_of)
        case AnyOf():
            return any(_negates_review(child) for child in condition.any_of)
        case _:
            return False


def _page_branch_overlaps(
    step: AgentStep,
    page_branch: str,
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep],
) -> list[str]:
    """A page branch that a step's delivery probe (`spec/42-*`) also finds makes that step's
    `{slug}` ambiguous for the whole ticket, and can satisfy its `branch_exists` on the page
    alone. Both names read every placeholder as `*`, and either glob matching the other is an
    overlap: that catches every name that extends or specialises a step branch."""
    page = globbed(page_branch)
    for other in by_name.values():
        if not isinstance(other, AgentStep):
            continue
        glob = globbed(other.workspace.branch)
        if fnmatchcase(page, glob) or fnmatchcase(glob, page):
            return [
                f"Step {step.name!r}: preview.page.branch {page_branch!r} overlaps step "
                f"{other.name!r}'s workspace.branch {other.workspace.branch!r}. A page branch "
                "must be named apart from every step branch."
            ]
    return []


def _review_gate_problems(
    step: str, gate_name: str, by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep]
) -> list[str]:
    """A change request rejects `gate_name` and expects the rework to land back on `step`, whose
    preview the reviewer was looking at. Any other shape starts the new attempt somewhere the
    reviewer's feedback does not describe, so the parser refuses it rather than leaving the loop
    to guess."""
    where = f"Step {step!r}: preview.reviewGate {gate_name!r}"
    gate = by_name.get(gate_name)
    if not isinstance(gate, GateStep):
        return [f"{where} is not a human_gate step."]
    problems: list[str] = []
    on_reject = gate.gate.on_reject
    if on_reject is None or on_reject.rerun_step != step:
        problems.append(
            f"{where} must send rework back to {step!r}. Its gate.onReject.rerunStep is "
            f"{None if on_reject is None else on_reject.rerun_step!r}."
        )
    seen = {step}
    current = by_name[step].next
    while current not in seen and current != gate_name and current in by_name:
        seen.add(current)
        current = by_name[current].next
    if current != gate_name:
        problems.append(f"{where} is not reached from {step!r} by following next.")
    return problems


def _reachable(
    by_name: Mapping[str, AgentStep | GateStep | ActionStep | CheckStep], start: str
) -> set[str]:
    """Steps reachable from `start` via `next` and gate rework edges."""
    seen = {start}
    queue = deque([start])
    while queue:
        step = by_name.get(queue.popleft())
        if step is None:
            continue
        edges = [step.next]
        if isinstance(step, GateStep) and step.gate.on_reject is not None:
            edges.append(step.gate.on_reject.rerun_step)
        for target in edges:
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return seen
