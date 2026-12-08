"""RunSpec shaping: the prompt and MCP-config documents, and the spawn-time refusals of specs
this adapter cannot honour."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from runtime.adapters._cli.environment import (
    refuse_model_alias,
    refuse_unverifiable_expectations,
)
from runtime.adapters.claude_cli.cli import (
    MCP_KEY_ARGS,
    MCP_KEY_COMMAND,
    MCP_KEY_ENV,
    MCP_KEY_HEADERS,
    MCP_KEY_TYPE,
    MCP_KEY_URL,
    MCP_ROOT_KEY,
)
from runtime.contract import (
    McpServerSpec,
    McpTransport,
    RunSpec,
)


def build_mcp_config(
    servers: Sequence[McpServerSpec], secrets: Mapping[str, str]
) -> dict[str, Any]:
    """`RunSpec.mcp` -> the CLI's `--mcp-config` document.

    `{secrets.KEY}` references are rendered against the same secrets the child process is given,
    and one nobody injected raises `SpawnError` before the file exists (contract.McpServerSpec).
    """
    entries: dict[str, Any] = {}
    for server in servers:
        if server.transport is McpTransport.STDIO:
            entry: dict[str, Any] = {MCP_KEY_COMMAND: server.command}
            if server.args:
                entry[MCP_KEY_ARGS] = list(server.args)
            env = server.rendered_env(secrets)
            if env:
                entry[MCP_KEY_ENV] = env
        else:
            entry = {MCP_KEY_TYPE: server.transport.value, MCP_KEY_URL: server.url}
            headers = server.rendered_headers(secrets)
            if headers:
                entry[MCP_KEY_HEADERS] = headers
        entries[server.name] = entry
    return {MCP_ROOT_KEY: entries}


def mcp_tool_patterns(spec: RunSpec) -> tuple[str, ...]:
    """`--allowed-tools` entries for the declared servers: `mcp__<server>__<tool-pattern>`.

    A server with no `tools_allow` yields the bare `mcp__<server>`, which is how the CLI spells
    "every tool this server exposes". See `FLAG_ALLOWED_TOOLS` for how much this actually binds.
    """
    patterns: list[str] = []
    for server in spec.mcp:
        if server.tools_allow:
            patterns += [f"mcp__{server.name}__{tool}" for tool in server.tools_allow]
        else:
            patterns.append(f"mcp__{server.name}")
    return tuple(patterns)


def _reject_unverifiable_expectations(spec: RunSpec) -> None:
    refuse_unverifiable_expectations("ClaudeCliAdapter", spec)


def _reject_model_alias(model: str) -> None:
    refuse_model_alias(model, "claude-haiku-4-5")
