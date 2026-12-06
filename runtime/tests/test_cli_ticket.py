"""`factorial-ticket` as a host run gets it: the file a launch writes under the worker's own
interpreter, the values the agent's environment carries for it, and the PATH that finds it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from runtime import ticket_command
from runtime.adapters._cli.launch import on_path
from runtime.adapters._cli.ticket import TICKET_SCRIPT, ticket_env, ticket_script


def test_the_script_is_the_command_under_the_interpreter_it_names() -> None:
    first, _, rest = ticket_script("/usr/bin/env python3").partition("\n")
    assert first == "#!/usr/bin/env python3"
    assert rest == Path(ticket_command.__file__).read_text()


def test_the_script_runs_under_the_workers_interpreter(tmp_path: Path) -> None:
    script = tmp_path / TICKET_SCRIPT
    script.write_text(ticket_script(f"{sys.executable} -I"))
    script.chmod(0o700)
    done = subprocess.run(
        [str(script), "view"],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 1 and "FACTORIAL_TICKET_PATH" in done.stderr


def test_the_ticket_values_are_the_ticket_env_alone() -> None:
    secrets = {
        "GH_TOKEN": "ghs_x",
        "FACTORIAL_TICKET_KEY": "REF-12",
        "FACTORIAL_TICKET_PATH": "none",
        "FACTORIAL_GATEWAY_TOKEN": "fgt_x",
    }
    assert ticket_env(secrets) == {
        "FACTORIAL_TICKET_KEY": "REF-12",
        "FACTORIAL_TICKET_PATH": "none",
    }


def test_on_path_puts_the_folder_first_once() -> None:
    assert on_path({"PATH": "/usr/bin:/r/bin"}, Path("/r/bin"))["PATH"] == "/r/bin:/usr/bin"
    assert on_path({}, Path("/r/bin"))["PATH"] == "/r/bin"
