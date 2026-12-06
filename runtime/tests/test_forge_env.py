"""The run's forge comes from what the orchestrator names, never from a host name."""

from __future__ import annotations

import pytest

from runtime.adapters._cli.environment import agent_git_identity, git_env
from runtime.adapters._cli.forge import forge_env, run_forge
from runtime.contract import ForgeTarget, SpawnError, SpawnReason

TOKEN = "ghs_forgeEnvTestToken"  # gitleaks:allow
GHES = "ghe.example.com"


def test_an_enterprise_server_host_gets_githubs_credential_helper() -> None:
    env = git_env({"GH_TOKEN": TOKEN, **forge_env(ForgeTarget(git_host=GHES))})

    assert env["GIT_CONFIG_KEY_1"] == f"credential.https://{GHES}.helper"
    assert "username=x-access-token" in env["GIT_CONFIG_VALUE_1"]
    assert env["GH_HOST"] == GHES
    assert env["GH_ENTERPRISE_TOKEN"] == TOKEN
    assert "GITLAB_TOKEN" not in env
    assert "GITLAB_HOST" not in env


def test_a_host_without_a_forge_kind_is_github() -> None:
    assert run_forge({"GIT_HTTP_HOST": "gitlab.example.com"}) == ("github", "gitlab.example.com")
    assert run_forge({}) == ("github", "github.com")
    assert run_forge({"GIT_FORGE": "gitlab"}) == ("gitlab", "gitlab.com")


def test_github_com_adds_nothing() -> None:
    assert forge_env(ForgeTarget()) == {}
    assert forge_env(ForgeTarget(git_host="github.com")) == {}
    assert "GH_HOST" not in git_env({"GH_TOKEN": TOKEN})


def test_a_gitlab_run_with_no_host_is_refused() -> None:
    with pytest.raises(SpawnError, match="names no GitLab host") as refused:
        git_env({"GH_TOKEN": TOKEN, "GIT_FORGE": "gitlab"})
    assert refused.value.reason is SpawnReason.CONFIG


def test_the_bot_commits_from_its_own_hosts_noreply_domain() -> None:
    assert agent_git_identity("bot")["GIT_AUTHOR_EMAIL"] == "bot@users.noreply.github.com"
    assert agent_git_identity("bot", GHES)["GIT_COMMITTER_EMAIL"] == f"bot@users.noreply.{GHES}"
