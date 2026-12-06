"""The run's forge as environment: the orchestrator names it, both in the RunSpec and in the
credentials a resume or a renewal hands back, so nothing here reads a forge off a host name."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

from runtime.contract import ForgeTarget

__all__ = ["ENV_GIT_API", "ENV_GIT_FORGE", "ENV_GIT_HOST", "RunForge", "forge_env", "run_forge"]

#: The forge kind and the git host it answers on.
type RunForge = tuple[Literal["github", "gitlab"], str]

ENV_GIT_FORGE: Final = "GIT_FORGE"
ENV_GIT_HOST: Final = "GIT_HTTP_HOST"
ENV_GIT_API: Final = "GIT_API_URL"

_PUBLIC: Final = {"github": "github.com", "gitlab": "gitlab.com"}


def forge_env(forge: ForgeTarget) -> dict[str, str]:
    """`forge` as the variables `run_forge` reads; none for github.com, as before."""
    if forge.kind == "github" and forge.git_host in ("", "github.com"):
        return {}
    env = {ENV_GIT_FORGE: forge.kind}
    if forge.git_host:
        env[ENV_GIT_HOST] = forge.git_host
    if forge.api_url:
        env[ENV_GIT_API] = forge.api_url
    return env


def run_forge(env: Mapping[str, str]) -> RunForge:
    """The forge kind and git host `env` names. No `GIT_FORGE` is GitHub, whatever the host."""
    kind: Literal["github", "gitlab"] = "gitlab" if env.get(ENV_GIT_FORGE) == "gitlab" else "github"
    return kind, env.get(ENV_GIT_HOST) or _PUBLIC[kind]
