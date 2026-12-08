"""`agents/<name>/agent.yaml`."""

from __future__ import annotations

from typing import Any, Final, Literal, Self

from pydantic import Field, model_validator

from orchestrator.config.models.common import (
    Duration,
    SecretDecl,
    SpecVersion,
    _Base,
    _unique_across_scopes,
)
from orchestrator.config.models.mcp import McpRefs

# ---------------------------------------------------------------------- agent manifest

#: Size aliases resolve to names the API rejects, so the agent dies on its first turn.
#: Rejected here rather than in the adapter: a manifest that cannot possibly run is invalid
#: config, whichever runtime reads it.
_SIZE_ALIASES: Final[frozenset[str]] = frozenset(
    {"opus", "sonnet", "haiku", "claude-opus", "claude-sonnet", "claude-haiku"}
)


class Prompts(_Base):
    """Paths relative to the manifest's folder. Prompts are markdown files, never inline YAML."""

    system: str
    instructions: str


class Skills(_Base):
    local: tuple[str, ...] = ()  # from this agent's skills/ directory
    shared: tuple[str, ...] = ()  # from the .factorial-level skills/ directory

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        _unique_across_scopes("skills", self.local, self.shared)
        return self


class Limits(_Base):
    """Run caps, kept nested so the manifest stays runtime-neutral."""

    #: Accepted and never read. A session renews its token every hour, so nothing bounds on it.
    #: The FIELD has to stay declared: `extra="forbid"` would otherwise refuse fleet manifests
    #: and pinned snapshots that still carry it.
    max_duration: Duration | None = None
    max_turns: int | None = Field(default=None, ge=1)


class Permissions(_Base):
    """Requested GitHub App permission scopes for this agent, scope name -> `read` | `write`.

    Named fields plus `extra="forbid"` are what make `workflows` structurally undeclarable:
    CI runs agent-authored code with repo secrets before any human sees it, so the App must
    never hold `workflows: write` and a manifest must not be able to ask for it (design.md §7.2).

    No `permissions:` key at all means the default profile (`github/scopes.py`'s
    `APP_PERMISSIONS`), never "nothing". Shape only — enforcement against a project's ceiling
    lives in `orchestrator.factorial.permission_policy`.
    """

    contents: Literal["read", "write"] | None = None
    issues: Literal["read", "write"] | None = None
    pull_requests: Literal["read", "write"] | None = None
    metadata: Literal["read", "write"] | None = None
    checks: Literal["read", "write"] | None = None
    actions: Literal["read", "write"] | None = None


class AgentManifest(_Base):
    """A parsed `agents/<name>/agent.yaml`. Folder name must equal `name` (loader checks)."""

    spec_version: SpecVersion = Field(alias="specVersion")
    kind: Literal["Agent"]
    name: str = Field(min_length=1)
    description: str | None = None
    prompts: Prompts
    skills: Skills = Skills()
    #: MCP servers this agent may call, by name from `.factorial/.mcp.json` (design.md §7.5).
    #: Absent means none. The mapping form is the legacy layout, kept for pinned snapshots.
    mcp: tuple[str, ...] | McpRefs = ()
    model: str = Field(min_length=1)
    limits: Limits
    secrets: tuple[SecretDecl, ...] = ()
    #: Requested GitHub App permission scopes, checked against the project's operator-owned
    #: `permission_ceiling` on every resolution. Absent means the default profile, not nothing
    #: — see `Permissions`.
    permissions: Permissions | None = None
    #: Ignored: the process's Runtime says which CLI runs the agent. Accepted so a manifest that
    #: still has the block parses.
    runtime: Any = Field(default=None, exclude=True)

    @property
    def mcp_names(self) -> tuple[str, ...]:
        """Every server this agent selects, whichever form `mcp:` takes."""
        if isinstance(self.mcp, McpRefs):
            return (*self.mcp.local, *self.mcp.shared)
        return self.mcp

    @model_validator(mode="after")
    def _check_mcp_unique(self) -> Self:
        if not isinstance(self.mcp, McpRefs):
            repeated = sorted({name for name in self.mcp if self.mcp.count(name) > 1})
            if repeated:
                raise ValueError(f"mcp lists {', '.join(repeated)} more than once.")
        return self

    @model_validator(mode="after")
    def _check_model_id(self) -> Self:
        model = self.model.strip()
        if (
            model.lower() in _SIZE_ALIASES
            or model.endswith("-latest")
            or not any(char.isdigit() for char in model)
        ):
            raise ValueError(
                f"Model {self.model!r} looks like a size alias. Use a concrete, versioned model "
                "ID, for example 'claude-haiku-4-5-20251001'. An alias resolves to a name the "
                "API rejects, and the agent fails on its first turn."
            )
        return self
