"""`.mcp.json` and the MCP server manifests an agent selects from."""

from __future__ import annotations

import re
from typing import Any, Final, Literal, Self

from pydantic import Field, model_validator

from orchestrator.config.models.common import (
    SECRET_REF,
    SecretDecl,
    SpecVersion,
    _Base,
    _unique_across_scopes,
)

# ------------------------------------------------------------------------ mcp servers


#: A server is addressed by name inside the container and in tool names
#: (`mcp__<server>__<tool>`), so the name has to survive both.
_MCP_NAME: Final = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: A stdio server runs a command beside the run's live `GH_TOKEN`. A floating version changes
#: the code running there with no config change and no new pin.
_FLOATING_VERSIONS: Final[frozenset[str]] = frozenset(
    {"latest", "next", "canary", "beta", "alpha", "dev", "main", "master", "edge", "*"}
)


class McpHttp(_Base):
    """`transport: http | sse`. HTTPS only: headers usually carry a credential."""

    url: str = Field(min_length=1)
    #: Values may contain `{secrets.KEY}` references; see `SECRET_REF`.
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_scheme(self) -> Self:
        if not self.url.lower().startswith("https://"):
            raise ValueError(
                f"MCP server URL {self.url!r} must use https://, because its headers carry "
                "credentials."
            )
        return self


class McpStdio(_Base):
    """`transport: stdio`. Arbitrary code in the agent's container; versions must be pinned."""

    command: str = Field(min_length=1)
    args: tuple[str, ...] = ()
    #: Values may contain `{secrets.KEY}` references; see `SECRET_REF`.
    env: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_pinned(self) -> Self:
        floating = [arg for arg in self.args if _is_floating(arg)]
        if floating:
            raise ValueError(
                f"stdio arg(s) {', '.join(repr(arg) for arg in floating)} name a floating "
                "version. Pin an exact one, for example '@acme/mcp@1.4.2'. A floating tag changes "
                "the code running beside a live GH_TOKEN without changing any pinned config."
            )
        return self


def _is_floating(arg: str) -> bool:
    """`@acme/pkg@latest`, `pkg@main` — a version specifier that is not a version."""
    _, sep, version = arg.rpartition("@")
    if not sep or not version:
        return False
    return version.strip().lower() in _FLOATING_VERSIONS


class McpTools(_Base):
    """Which of a server's tools the agent may call, as `fnmatch` patterns.

    Empty `allow` means every tool the server exposes; the project's operator allowlist still has
    to permit it. On the claude-cli substrate tool narrowing is best-effort — server-level
    containment is the structural part (design.md §7.5).
    """

    allow: tuple[str, ...] = ()


class McpServerManifest(_Base):
    """One MCP server: an entry of `.factorial/.mcp.json`, mapped by `loader.parse_mcp_json`,
    or a legacy `mcp/<name>.yaml` that a pinned snapshot still reads.

    Runtime-neutral like `agent.yaml`: what the server is, never how a substrate wires it up.
    `name` is what an agent references and what the tool prefix is built from.
    """

    spec_version: SpecVersion = Field(alias="specVersion")
    kind: Literal["McpServer"]
    name: str = Field(min_length=1)
    description: str | None = None
    transport: Literal["http", "sse", "stdio"]
    http: McpHttp | None = None
    stdio: McpStdio | None = None
    #: What must be minted for this server — a manifest, not a boundary, as in `agent.yaml`.
    secrets: tuple[SecretDecl, ...] = ()
    tools: McpTools = McpTools()
    #: `true` (default): a server that will not connect fails the run with a reason. `false`: the
    #: run proceeds without it. Degrading silently makes a config bug look like a bad prompt.
    required: bool = True

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not _MCP_NAME.match(self.name):
            raise ValueError(
                f"MCP server name {self.name!r} must be lowercase letters, digits and dashes, "
                "because it becomes a tool prefix (`mcp__<server>__<tool>`)."
            )
        if self.transport == "stdio":
            if self.stdio is None:
                raise ValueError("The transport is 'stdio', but no `stdio:` block was given.")
            if self.http is not None:
                raise ValueError("The transport is 'stdio', so an `http:` block does not apply.")
        else:
            if self.http is None:
                raise ValueError(
                    f"The transport is {self.transport!r}, but no `http:` block was given."
                )
            if self.stdio is not None:
                raise ValueError(
                    f"The transport is {self.transport!r}, so a `stdio:` block does not apply."
                )

        undeclared = sorted(set(self.secret_refs()) - {decl.key for decl in self.secrets})
        if undeclared:
            raise ValueError(
                f"Value(s) reference undeclared secret(s) {', '.join(undeclared)}. Add them to "
                "this server's `secrets:` block. Factorial resolves only that list at spawn, so "
                "an undeclared reference reaches the runtime unrendered."
            )
        return self

    def _templated_values(self) -> tuple[str, ...]:
        if self.http is not None:
            return (self.http.url, *self.http.headers.values())
        if self.stdio is not None:
            return tuple(self.stdio.env.values())
        return ()  # unreachable: the validator above requires exactly one block

    def secret_refs(self) -> tuple[str, ...]:
        """Secret keys named by `{secrets.KEY}` anywhere in this server, first-seen order."""
        seen: dict[str, None] = {}
        for value in self._templated_values():
            for match in SECRET_REF.finditer(value):
                seen.setdefault(match.group(1), None)
        return tuple(seen)


class McpJsonExtras(_Base):
    """The `"factorial"` key of one `.mcp.json` server entry: what the standard shape has no
    place for. Other tools that read the file ignore the key."""

    description: str | None = None
    secrets: tuple[SecretDecl, ...] = ()
    #: `fnmatch` patterns, as `McpTools.allow`.
    tools: tuple[str, ...] = ()
    required: bool = True


class McpJsonServer(_Base):
    """One entry under `mcpServers`, in the shape Claude Code and other clients read: stdio is
    `{command, args, env}` with no `type` or `type: "stdio"`, http is `{type, url, headers}`."""

    type: Literal["stdio", "http", "sse"] | None = None
    command: str | None = None
    args: tuple[str, ...] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    factorial: McpJsonExtras = McpJsonExtras()

    def manifest_data(self, name: str) -> dict[str, Any]:
        """This entry as `McpServerManifest` input, so one validator judges both layouts."""
        transport = self.type or "stdio"
        extras = self.factorial
        data: dict[str, Any] = {
            "specVersion": "factorial/v1",
            "kind": "McpServer",
            "name": name,
            "description": extras.description,
            "transport": transport,
            "secrets": [decl.model_dump(exclude_none=True) for decl in extras.secrets],
            "tools": {"allow": list(extras.tools)},
            "required": extras.required,
        }
        stdio = {
            key: value
            for key, value in (("command", self.command), ("args", self.args), ("env", self.env))
            if value is not None
        }
        http = {
            key: value for key, value in (("url", self.url), ("headers", self.headers))
            if value is not None
        }
        if transport == "stdio":
            if http:
                raise ValueError(
                    f"{', '.join(sorted(http))} apply to an http server; set `type` to \"http\"."
                )
            data["stdio"] = stdio
        else:
            if stdio:
                raise ValueError(
                    f"{', '.join(sorted(stdio))} apply to a stdio server, and `type` is "
                    f"{transport!r}."
                )
            data["http"] = http
        return data


class McpJsonFile(_Base):
    """`.factorial/.mcp.json`: every MCP server the repo defines. An agent picks from it by name
    in its `mcp:` list."""

    mcp_servers: dict[str, McpJsonServer] = Field(alias="mcpServers")


class McpRefs(_Base):
    """The legacy `mcp: {local, shared}` selection, read only from a pinned snapshot that
    predates `.mcp.json` (tech-stack decision 116). New config refuses it (`loader`).

    Names only: narrowing tools per agent would put one policy in two files that can disagree,
    so a server needing a different tool set is a different server.
    """

    local: tuple[str, ...] = ()  # from this agent's mcp/ directory
    shared: tuple[str, ...] = ()  # from the .factorial-level mcp/ directory

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        _unique_across_scopes("mcp", self.local, self.shared)
        return self
