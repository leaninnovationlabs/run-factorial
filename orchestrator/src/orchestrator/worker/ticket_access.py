"""What a run is told about its ticket (decision 111): the values its `factorial-ticket` command
reads beside the run's secrets, set at spawn and at every resume, and the values its
instructions name the ticket by, substituted at spawn. Both come from the project's pairing and
the tracker's key grammar, never from the agent or a project secret."""

from __future__ import annotations

from typing import Literal

from pydantic import SecretStr

from orchestrator.adapters.bindings import ProjectBindings
from runtime.ticket_command import (
    ENV_TICKET_KEY,
    ENV_TICKET_PATH,
    ENV_TICKET_REPO,
    PATH_FORGE,
    PATH_NONE,
)

__all__ = ["TicketPath", "run_prompt_values", "ticket_path", "ticket_run_env"]

TicketPath = Literal["forge", "none"]


def ticket_path(bindings: ProjectBindings) -> TicketPath:
    """`forge` for an issue of the code repository, which the run's code-host token reaches;
    `none` for every other ticket, which no path reaches from the run (decision 112)."""
    return PATH_FORGE if bindings.ticket_in_code_repo else PATH_NONE


def ticket_run_env(bindings: ProjectBindings, key: str) -> dict[str, SecretStr]:
    """The run's ticket key and path, and on the forge path the repository the command reads
    the issue in. The none path names no repository."""
    path = ticket_path(bindings)
    env = {ENV_TICKET_KEY: SecretStr(key), ENV_TICKET_PATH: SecretStr(path)}
    if path == PATH_FORGE:
        env[ENV_TICKET_REPO] = SecretStr(bindings.tracker_ref)
    return env


def run_prompt_values(bindings: ProjectBindings, key: str) -> dict[str, str]:
    """`PROMPT_PLACEHOLDERS`' values for the ticket `key`. In a pull request of the code
    repository a bare `#12` names that repository's issue 12, and the host links and notes it
    there. So an issue of another repository on the same host is named with its repository, as
    `acme/issues#12`, and the closing line is empty unless the ticket is in the code
    repository."""
    grammar = bindings.tracker.keys
    reference = grammar.pr_reference(key)
    display, prefix = grammar.display(key), reference.title_prefix
    if not bindings.ticket_in_code_repo and bindings.tracker.kind == bindings.forge.kind:
        display = f"{bindings.tracker_ref}#{key}"
        prefix = f"[Issue {display}]"
    closing = reference.closing_line if bindings.ticket_in_code_repo else None
    return {
        "ticket_display": display,
        "pr_title_prefix": prefix,
        "pr_closing_line": closing or "",
    }
