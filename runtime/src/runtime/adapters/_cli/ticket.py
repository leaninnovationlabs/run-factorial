"""`factorial-ticket` as a run gets it (decision 111): the file a launch writes, and the values
the agent's environment and the delivery check carry for it. The command itself is
`runtime/ticket_command.py`."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from runtime import ticket_command
from runtime.ticket_command import TICKET_ENV

__all__ = ["TICKET_SCRIPT", "ticket_env", "ticket_script"]

TICKET_SCRIPT: Final = "factorial-ticket"


def ticket_script(interpreter: str) -> str:
    """The command as an executable file: a `#!` line naming `interpreter`, then its source."""
    source = Path(ticket_command.__file__).read_text(encoding="utf-8")
    return f"#!{interpreter}\n{source}"


def ticket_env(secrets: Mapping[str, str]) -> dict[str, str]:
    """The ticket values among `secrets`, which the agent's environment carries."""
    return {key: value for key, value in secrets.items() if key in TICKET_ENV}

