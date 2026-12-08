"""The child-process environment for a claude run. Git credentials and probe classification are
shared (`_cli/environment.py`)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from runtime.adapters._cli.environment import (
    agent_git_identity,
    config_env,
    credential_free_base,
    git_env,
    host_session_environment,
)
from runtime.adapters._cli.forge import run_forge
from runtime.adapters.claude_cli.auth import (
    AUTH_MODE_SUBSCRIPTION,
    require_api_key,
    require_oauth_token,
)
from runtime.adapters.claude_cli.cli import (
    ENV_AFK_PREFIX,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_CONFIG_DIR,
    ENV_DISABLE_AUTOUPDATER,
)
from runtime.adapters.claude_cli.tui import tui_env


def _credential_free_environment(
    secrets: Mapping[str, str], config_dir: Path
) -> dict[str, str]:
    """`credential_free_base` plus the harness-key fallback, the config dir and the autoupdater
    flag."""
    child = credential_free_base(secrets)
    if ENV_API_KEY not in child and os.environ.get(ENV_API_KEY):
        # The one host value carried beyond the allowlist: a child launched with no harness key
        # dies on its first turn and reads as a failed run. GitHub-shaped keys are never carried,
        # from any source. A subscription run strips it again (`tui_environment`).
        child[ENV_API_KEY] = os.environ[ENV_API_KEY]
    child[ENV_CONFIG_DIR] = str(config_dir)
    child[ENV_DISABLE_AUTOUPDATER] = "1"
    return child


def tui_credential(secrets: Mapping[str, str], auth_mode: str) -> str:
    """The one credential a host run's CLI sees, from the store: the real key, as
    no proxy stands between a host and the API. `tui_env` and the seed's approved tail take this
    same value, or the TUI opens on the "use this API key?" dialog."""
    if auth_mode == AUTH_MODE_SUBSCRIPTION:
        return require_oauth_token(secrets)
    return require_api_key(secrets)


def tui_environment(
    secrets: Mapping[str, str],
    *,
    config_dir: Path,
    home: Path,
    signals_path: Path,
    auth_mode: str,
    credential: str,
    credential_less: bool,
    config_sha: str | None,
    bot_login: str,
) -> dict[str, str]:
    """The complete environment of a host run's CLI, which `launch.sh` reads from
    its env file: what a session keeps of the worker's (`host_session_environment`), then the
    git credential, the agent's git identity and the run's secrets, or the constructed
    `credential="none"` environment with that identity, with no AFK timer from any source.
    Either way its HOME is `home`, the run's own (`HOME_DIRNAME`). `tui_env` and the config pin
    come last.
    """
    identity = agent_git_identity(bot_login, run_forge(secrets)[1])
    if credential_less:
        env = identity | _credential_free_environment(secrets, config_dir)
    else:
        host = host_session_environment((ENV_BASE_URL,))
        env = {**host, **git_env(secrets), **identity, **secrets}
    env = {key: value for key, value in env.items() if not key.startswith(ENV_AFK_PREFIX)}
    if auth_mode == AUTH_MODE_SUBSCRIPTION:
        env.pop(ENV_API_KEY, None)
    env |= tui_env(
        config_dir=str(config_dir),
        signals_path=str(signals_path),
        auth_mode=auth_mode,
        credential=credential,
    )
    env["HOME"] = str(home)
    return env | config_env(config_sha)
