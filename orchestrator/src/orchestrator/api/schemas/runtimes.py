from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
)

from orchestrator.api.schemas.admin import ForgeDisplayOut
from orchestrator.api.schemas.common import _Out
from orchestrator.db.models import RuntimeType
from orchestrator.factorial.runtimes import SLUG_RE

__all__ = [
    "AuthFailureOut",
    "CredentialCheckOut",
    "CredentialTestOut",
    "RuntimeCheckIn",
    "RuntimeCheckOut",
    "RuntimeCredentialIn",
    "RuntimeCredentialList",
    "RuntimeCredentialName",
    "RuntimeCredentialOut",
    "RuntimeIn",
    "RuntimeLoginOut",
    "RuntimeLoginStatusOut",
    "RuntimeOptionsOut",
    "RuntimeOut",
    "RuntimePatch",
    "RuntimeProjectOut",
    "RuntimeTemplateBuildOut",
]


# ----------------------------------------------------------------------------- runtimes
#
# Operator-owned substrates a repo's `process.yaml` may only REFERENCE by slug (design.md §7.5's
# trust direction; `factorial.runtimes` for the vocabulary).


class RuntimeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(pattern=SLUG_RE.pattern)
    name: str = Field(min_length=1)
    type: RuntimeType
    #: Validated per type by the route (`parse_runtime_details`); empty for every type today.
    details: dict[str, Any] = Field(default_factory=dict)
    #: Operator notes; the route checks the shape (`parse_runtime_metadata`) so the 422 can name
    #: the offending key the way `details` does.
    metadata: dict[str, Any] = Field(default_factory=dict)
    #: Keys stored with the runtime, by credential name; write-only like the credential routes.
    credentials: dict[str, SecretStr] = Field(default_factory=dict)


class RuntimeCheckIn(BaseModel):
    """Keys to test before a runtime exists; nothing in it is stored."""

    model_config = ConfigDict(extra="forbid")

    type: RuntimeType
    details: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, SecretStr] = Field(default_factory=dict)


class RuntimeOptionsOut(_Out):
    #: `<runtime.type>@<details.isolation>` entries this deployment offers, sorted.
    offered: list[str]
    #: The offered entries the Factorial Managed Key covers, sorted; empty when it covers none.
    managed_sandbox: list[str]
    #: Whether a `claude_api` runtime may use the Factorial Claude key (decision 105).
    managed_model: bool = False


class ManagedDefaultOut(_Out):
    #: Whether this deployment can seed the Factorial Managed runtime at all.
    offered: bool
    #: Whether this organization holds a runtime with its slug.
    present: bool


class RuntimePatch(BaseModel):
    """`slug` and `type` are immutable — repos pin the first, credentials are shaped by the
    second — so a body naming either is a 422, never a silent no-op."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1)
    details: dict[str, Any] | None = None
    #: A present value replaces the whole map, as `details` does.
    metadata: dict[str, Any] | None = None


class RuntimeCredentialOut(_Out):
    """What the page may show of a stored credential: its name and the row's own clocks.
    `updated_at` moves on a replace (the 0011 trigger); `created_at` never does."""

    name: str
    created_at: datetime
    updated_at: datetime


class AuthFailureOut(_Out):
    """The newest run on a runtime that failed or idled on a refused credential."""

    at: datetime
    #: The run's `failure_reason`, or the idle turn's error, that matched.
    reason: str
    #: `<owner/repo>#<issue>`.
    ticket: str
    ticket_id: int


class CredentialCheckOut(_Out):
    ok: bool
    #: A fixed sentence: never the vendor's body, which can echo the credential.
    detail: str


class CredentialTestOut(CredentialCheckOut):
    #: `codex_subscription`: the stored login's expiry was read, and OpenAI was not asked.
    local: bool
    #: An E2B runtime's team key, checked beside the vendor credential.
    e2b: CredentialCheckOut | None = None


class RuntimeOut(_Out):
    id: int
    #: The owning organization's slug; `slug` is unique within it only.
    organization: str
    slug: str
    name: str
    type: str
    details: dict[str, Any]
    metadata: dict[str, str]
    #: Names only, like `ProjectDetail.secret_names`; there is no read-back for values.
    credential_names: list[str]
    #: The same rows with their timestamps, ordered by name like `credential_names`.
    credentials: list[RuntimeCredentialOut]
    #: Projects whose latest process version names this slug (`api.bindings`); the same rule
    #: `GET /runtimes/{id}/projects` reads.
    connected_projects: int
    last_auth_failure: AuthFailureOut | None = None
    #: Whose E2B team the sandboxes run in. A managed runtime stores no E2B_API_KEY and no
    #: `details.template`: the deployment provides both.
    sandbox_key: Literal["own", "managed"]
    #: The build a new sandbox boots: `details.template` for an own key, the deployment's build
    #: for a managed one.
    template: str | None
    #: Why a managed runtime cannot start a new sandbox, or null. An own runtime's gaps read as
    #: before, from `credential_names` and `template`.
    sandbox_gap: str | None = None
    created_at: datetime
    updated_at: datetime


class RuntimeTemplateBuildOut(_Out):
    """One ready template build in an E2B runtime's team: a pin the runtime may boot."""

    pin: str
    template: str
    build_id: str
    created_at: datetime
    cpu_count: int
    memory_mb: int
    #: Whether the template's name ends in the runtime's harness and a CLI version
    #: (`claude-2-1-310`), the name the builder gives it — the likely pick, never a rule.
    matches_harness: bool
    #: Whether it passed the session smoke; the worker refuses every other build (decision 25).
    verified: bool


class RuntimeCheckOut(_Out):
    model: CredentialCheckOut
    local: bool
    e2b: CredentialCheckOut | None = None
    #: The sandbox team's ready builds; empty unless the team key passed its check.
    templates: list[RuntimeTemplateBuildOut]


class RuntimeProjectOut(_Out):
    """One project bound to a runtime — enough to link to it and to its repository."""

    id: int
    name: str
    github_repo: str
    #: Where the repository link opens.
    forge: ForgeDisplayOut | None = None


class RuntimeCredentialIn(BaseModel):
    """Write-only, like `SecretValueIn`: encrypted on arrival, never read back over the API."""

    value: str = Field(min_length=1)


class RuntimeCredentialName(BaseModel):
    name: str


class RuntimeCredentialList(BaseModel):
    names: list[str]


class RuntimeLoginOut(BaseModel):
    """A started device-auth login: what the operator must open and type. The code is handed to
    the client here and recorded nowhere else."""

    session_id: str
    verification_url: str
    user_code: str
    expires_at: datetime


class RuntimeLoginStatusOut(BaseModel):
    session_id: str
    status: Literal["pending", "complete", "failed", "expired"]
    #: Why, for `failed` — the CLI's last lines. `None` otherwise.
    detail: str | None = None
