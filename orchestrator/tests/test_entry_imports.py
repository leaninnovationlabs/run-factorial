"""Each process of the image imports on its own, with the settings production gives it.

Loading the settings with `FACTORIAL_RUNTIME__OFFERED` set imports the runtimes, which import the
GitHub client. A module above that client that the client also imports then fails the process at
start, and no in-process test sees it: pytest has imported everything already.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_MODULES = (
    "orchestrator.settings",
    "orchestrator.container",
    "orchestrator.setup",
    "orchestrator.api.serve",
    "orchestrator.worker.__main__",
    "orchestrator.terminal.__main__",
    "orchestrator.assistant.__main__",
    "orchestrator.forge.hosts",
    "orchestrator.github.client",
    "orchestrator.adapters",
)
# As migrations/env.py does: the settings are loaded with only the models imported.
_MIGRATIONS = (
    "import orchestrator.db; from orchestrator.settings import get_settings; get_settings()"
)


@pytest.mark.parametrize(
    "code", [*(f"import {name}" for name in _MODULES), _MIGRATIONS], ids=lambda code: code[7:45]
)
@pytest.mark.parametrize("offered", ["", "claude_api@e2b,codex_api@e2b"])
def test_it_imports_first(code: str, offered: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACTORIAL_")}
    if offered:
        env["FACTORIAL_RUNTIME__OFFERED"] = offered
        env["FACTORIAL_RUNTIME__E2B__DEPLOYMENT"] = "imports"
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr[-600:]
