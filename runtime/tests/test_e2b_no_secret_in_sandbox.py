"""The guard on decision 25 across every way a run reaches a sandbox: each harness, each auth
mode, each forge, and each way a session starts. Every credential is a unique canary, so a leak
names itself. The two things a sandbox may hold are the codex subscription's `auth.json` and a
secret the project marked exposed; everything else rides the egress proxy's headers, which live
in E2B's control plane, never in the sandbox.

There is no batch spawn to cover: every E2B run is a session, so the spawn kinds are a fresh
spawn, a resume after an interrupt, and a rework adopting a kept session."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest
from fake_e2b import FakeSandbox, FakeSandboxClient, Script, TuiScript, codex_turn
from pydantic import SecretStr
from test_e2b_adapter import at_prompt

from runtime.adapters.e2b import ClaudeE2bAdapter, CodexE2bAdapter, E2bAdapter
from runtime.adapters.e2b import adapter as adapter_module
from runtime.adapters.e2b.codex import AUTH_PATH
from runtime.adapters.e2b.layout import ENV
from runtime.contract import (
    AgentPrompts,
    ForgeTarget,
    McpServerSpec,
    McpTransport,
    ResumeFrom,
    RunSpec,
    RunStatus,
    SecretRoute,
    Workspace,
)

pytestmark = pytest.mark.asyncio

MODEL = "canary-model-9f3a1c"
GIT = "canary-git-4b7e2d"
MCP = "canary-mcp-c81f05"
ROUTED = "canary-routed-2a9d6e"
E2B_KEY = "e2b_canarye2b7c3f18"  # gitleaks:allow
EXPOSED = "canary-exposed-5e0b4a"
#: The fresh values a resume or a rework is handed: a leak on the second launch must show too.
FRESH = {name: f"{value}-fresh" for name, value in {"model": MODEL, "git": GIT}.items()}

GITLAB = "gitlab.example.com"
MCP_HOST = "mcp.example.com"
ROUTE_HOST = "backboard.railway.com"
GITHUB_ALLOW = ("github.com", "api.github.com", "codeload.github.com", "*.githubusercontent.com")
MODEL_ALLOW = {
    "claude": ("api.anthropic.com",),
    "codex": ("api.openai.com", "chatgpt.com", "auth.openai.com"),
}
#: The host a model credential is set on; a codex subscription logs in from its file instead.
MODEL_INJECT = {
    ("claude", "api_key"): {"api.anthropic.com"},
    ("claude", "subscription"): {"api.anthropic.com"},
    ("codex", "api_key"): {"api.openai.com"},
    ("codex", "subscription"): set(),
}
MODEL_SECRET = {
    ("claude", "api_key"): "ANTHROPIC_API_KEY",
    ("claude", "subscription"): "CLAUDE_CODE_OAUTH_TOKEN",
    ("codex", "api_key"): "OPENAI_API_KEY",
    ("codex", "subscription"): "CODEX_AUTH_JSON",
}


def _model_value(harness: str, auth: str, value: str) -> str:
    if (harness, auth) == ("codex", "subscription"):
        return f'{{"tokens": {{"refresh_token": "{value}"}}}}'
    return value


def _spec(harness: str, auth: str, forge: str, *, fresh: bool = False, **extra: object) -> RunSpec:
    model, git = (FRESH["model"], FRESH["git"]) if fresh else (MODEL, GIT)
    secrets = {
        "GH_TOKEN": SecretStr(git),
        MODEL_SECRET[harness, auth]: SecretStr(_model_value(harness, auth, model)),
        "DOCS_TOKEN": SecretStr(MCP),
        "RAILWAY_TOKEN_X": SecretStr(ROUTED),
        "DB_PASSWORD": SecretStr(EXPOSED),
    }
    if forge == "gitlab":
        # As the orchestrator grants them: a resume knows its forge from these alone.
        secrets |= {
            "GITLAB_TOKEN": SecretStr(git),
            "GIT_FORGE": SecretStr("gitlab"),
            "GIT_HTTP_HOST": SecretStr(GITLAB),
        }
    docs = McpServerSpec(
        name="docs",
        transport=McpTransport.HTTP,
        url=f"https://{MCP_HOST}/docs",
        headers={"Authorization": "Bearer {secrets.DOCS_TOKEN}"},
    )
    fields: dict[str, object] = {
        "agent": "impl-agent",
        "ticket": "GH-9",
        "workspace": Workspace(repo="acme/widgets", base="main", branch="impl/9-{slug}"),
        "prompts": AgentPrompts(system="You are the impl agent.", instructions="Build it."),
        "secrets": secrets,
        "model": "claude-haiku-4-5-20251001" if harness == "claude" else "gpt-5.1-codex",
        "mcp": (docs,),
        "egress": (ROUTE_HOST,),
        "secret_routes": (
            SecretRoute(name="RAILWAY_TOKEN_X", host=ROUTE_HOST, header="project-access-token"),
        ),
        "secret_env": ("DB_PASSWORD",),
        "forge": ForgeTarget(kind="gitlab", git_host=GITLAB) if forge == "gitlab" else None,
    }
    return RunSpec.model_validate({k: v for k, v in (fields | extra).items() if v is not None})


def _scripts(harness: str) -> list[Script]:
    if harness == "claude":
        return [Script(tui=at_prompt()), Script(tui=at_prompt())]
    return [
        Script(tui=TuiScript(steps=[codex_turn(meta=True)], consent=True)),
        Script(tui=TuiScript(steps=[codex_turn()], consent=True)),
    ]


async def _idle(adapter: E2bAdapter, run_id: str) -> None:
    for _ in range(10_000):
        if await adapter.status(run_id) is RunStatus.IDLE:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"run {run_id} never idled")


async def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    auth: str,
    forge: str,
    kind: str,
) -> FakeSandboxClient:
    client = FakeSandboxClient(scripts=_scripts(harness))
    # The real key path: the adapter builds its client from the runtime's E2B key.
    monkeypatch.setattr(adapter_module, "E2bSandboxClient", lambda key: client)
    cls = ClaudeE2bAdapter if harness == "claude" else CodexE2bAdapter
    adapter = cls(
        api_key=SecretStr(E2B_KEY),
        template="factorial-agent:build-1",
        state_root=tmp_path / "state",
        deployment="test",
        auth_mode=auth,
        poll_interval=0,
    )
    run_id = (await adapter.spawn(_spec(harness, auth, forge))).run_id
    await _idle(adapter, run_id)
    if kind == "resume":
        await adapter.interrupt(run_id)
        fresh = _spec(harness, auth, forge, fresh=True)
        await adapter.resume(run_id, "go on", fresh.secrets)
        await _idle(adapter, run_id)
    await adapter.finish(run_id)
    if kind == "rework":
        session = adapter_module._read_state(tmp_path / "state" / "runs" / run_id, run_id)
        session = session.session_id
        assert session is not None
        rework = _spec(
            harness,
            auth,
            forge,
            fresh=True,
            resume_from=ResumeFrom(run_id=run_id, session_id=session),
        )
        run_id = (await adapter.spawn(rework)).run_id
        await _idle(adapter, run_id)
        await adapter.finish(run_id)
    await adapter.drain()
    return client


def _held(sandbox: FakeSandbox) -> Mapping[str, str]:
    """Where in the sandbox each byte ever written and each command's env sits, by a label."""
    held: dict[str, str] = {}
    for path, content in sandbox.writes:
        # Every write, not the last per path: an overwrite must not hide an earlier secret.
        label = f"file {path}"
        held[label] = held.get(label, "") + "\n" + content.decode(errors="replace")
    for n, command in enumerate(sandbox.commands):
        held[f"command {n}"] = command.command
        held[f"env {n}"] = "\n".join(f"{k}={v}" for k, v in command.envs.items())
    held["metadata"] = "\n".join(f"{k}={v}" for k, v in sandbox.options.metadata.items())
    return held


def _canaries(harness: str, auth: str) -> dict[str, set[str]]:
    """Each canary and the places in the sandbox it may sit."""
    login = {f"file {AUTH_PATH}"} if (harness, auth) == ("codex", "subscription") else set()
    return {
        **{value: set() for value in (GIT, FRESH["git"], MCP, ROUTED, E2B_KEY)},
        MODEL: login,
        FRESH["model"]: login,
        EXPOSED: {f"file {ENV}"},
    }


@pytest.mark.parametrize("kind", ["spawn", "resume", "rework"])
@pytest.mark.parametrize("forge", ["github", "gitlab"])
@pytest.mark.parametrize("auth", ["api_key", "subscription"])
@pytest.mark.parametrize("harness", ["claude", "codex"])
async def test_no_canary_reaches_the_sandbox_and_egress_is_the_runs_hosts_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    auth: str,
    forge: str,
    kind: str,
) -> None:
    client = await _run(tmp_path, monkeypatch, harness, auth, forge, kind)
    sandbox = client.only()

    held = _held(sandbox)
    for canary, may_sit in _canaries(harness, auth).items():
        found = {where for where, text in held.items() if canary in text}
        assert found <= may_sit, f"{canary} in {sorted(found - may_sit)}"
    for state in (tmp_path / "state" / "runs").glob("*/state.json"):
        text = state.read_text("utf-8")
        for canary in _canaries(harness, auth):
            assert canary not in text, f"{canary} in {state}"

    forge_allow = (*GITHUB_ALLOW, GITLAB) if forge == "gitlab" else GITHUB_ALLOW
    allow = {*forge_allow, *MODEL_ALLOW[harness], MCP_HOST, ROUTE_HOST}
    forge_inject = {GITLAB} if forge == "gitlab" else {"github.com", "api.github.com"}
    inject = {*forge_inject, *MODEL_INJECT[harness, auth], MCP_HOST, ROUTE_HOST}
    created = sandbox.options.network.as_sdk(create=True)
    assert created["deny_out"] == ["0.0.0.0/0"]
    assert set(created["allow_out"]) == allow
    assert set(created["rules"]) == inject
    for network in sandbox.networks:
        policy = network.as_sdk(create=False)
        assert policy["deny_out"] == ["0.0.0.0/0"]
        assert set(policy["allow_out"]) <= allow
        assert set(policy["rules"]) <= inject
