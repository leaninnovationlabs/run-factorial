"""The config service on the chat surface: an approved proposal commits under §7.17's guard, which
lets it write agent and skill files, and its commit and event name the assistant (design.md §7.17,
§7.18 item 7)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Literal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.api.services.actor import Actor
from orchestrator.api.services.config import (
    ConfigCommitResult,
    ConfigDraft,
    _says_prohibition,  # pyright: ignore[reportPrivateUsage]
    check_config,
    commit_config,
)
from orchestrator.api.services.errors import Invalid
from orchestrator.config.scaffold.assemble import FileDelete, FileEdit
from orchestrator.db.models import ChatItem, ChatProposal, Event, Project
from orchestrator.events import EventType
from orchestrator.events.types import RequestedVia
from orchestrator.factorial import RepoConfigSource
from tests.api_harness import SeededChatTurn, agent_files, chat_toolbox, tool_refused
from tests.assistant_fakes import wipe_chat
from tests.test_config_commits import (
    PROCESS_PATH,
    FakeContents,
    FakeGitApi,
    blob,
    gated,
    lane,
    project_in,
    writer_for,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

CHAT = Actor.chat("operator@example.com", 7)
DASHBOARD = Actor.dashboard("operator@example.com")
MCP = Actor(by="operator@example.com", via=RequestedVia.MCP, mcp_token_id=3)
AGENTS = agent_files("plan-agent", "claude") | agent_files("build-agent", "claude")
PROMPT = ".factorial/agents/build-agent/instructions.md"
SKILL = ".factorial/skills/review/SKILL.md"


async def _commit(
    session: AsyncSession,
    base: Mapping[str, str],
    draft: ConfigDraft,
    actor: Actor,
    message: str | None = None,
) -> tuple[Project, FakeGitApi, ConfigCommitResult]:
    contents = FakeContents(base)
    api = FakeGitApi(contents)
    project = await project_in(session)
    result = await commit_config(
        session,
        RepoConfigSource(contents),
        writer_for(api),
        project,
        draft,
        actor=actor,
        message=message,
    )
    return project, api, result


async def _committed(session: AsyncSession, project: Project) -> Event:
    return (
        await session.scalars(
            select(Event).where(
                Event.project_id == project.id, Event.type == EventType.CONFIG_COMMITTED
            )
        )
    ).one()


async def test_chat_commit_writes_agent_and_skill_files(async_session: AsyncSession) -> None:
    base = AGENTS | {SKILL: "# review\n"}
    draft = ConfigDraft(
        content=lane(),
        edits=[
            FileEdit(PROMPT, "# tuned\n", blob("# instructions\n")),
            FileEdit(SKILL, "# review, tuned\n", blob("# review\n")),
        ],
    )

    _, api, result = await _commit(async_session, base, draft, CHAT)

    assert result.committed and result.warnings == []
    assert api.written[PROMPT] == "# tuned\n"
    assert api.written[SKILL] == "# review, tuned\n"


@pytest.mark.parametrize("actor", [CHAT, MCP], ids=["chat", "mcp"])
async def test_commit_creates_an_agent_no_process_names(
    async_session: AsyncSession, actor: Actor
) -> None:
    created = {
        path.replace("build-agent", "new-agent"): body
        for path, body in agent_files("new-agent", "claude").items()
    }
    draft = ConfigDraft(content=lane(), created=created)

    _, api, result = await _commit(async_session, AGENTS, draft, actor)

    assert result.committed, result
    assert all(api.written[path] == body for path, body in created.items())


@pytest.mark.parametrize("surface", ["chat", "mcp"])
async def test_commit_writes_a_new_agents_stubs(
    async_session: AsyncSession, surface: Literal["chat", "mcp"]
) -> None:
    project = await project_in(async_session)
    lacking = RepoConfigSource(FakeContents({}))

    check = await check_config(
        async_session, lacking, project, ConfigDraft(content=lane()), surface=surface
    )

    assert check.valid, check.blockers
    assert any(w.origin == "stub" for w in check.would_write)
    assert any(path.startswith(".factorial/agents/") for path in check.offered)


@pytest.mark.parametrize("actor", [CHAT, MCP], ids=["chat", "mcp"])
async def test_commit_that_drops_the_prohibition_warns(
    async_session: AsyncSession, actor: Actor
) -> None:
    before = "# rules\nNever merge, never self-approve, never add labels, never push to main.\n"
    base = AGENTS | {PROMPT: before}
    draft = ConfigDraft(content=lane(), edits=[FileEdit(PROMPT, "# rules\n", blob(before))])
    kept = ConfigDraft(content=lane(), edits=[FileEdit(PROMPT, f"{before}# more\n", blob(before))])

    _, api, result = await _commit(async_session, base, draft, actor)
    _, _, kept_result = await _commit(async_session, base, kept, actor)

    assert result.committed and api.written[PROMPT] == "# rules\n"
    assert result.warnings == [
        f"{PROMPT} no longer says agents never merge, self-approve, add labels, or push to main."
    ]
    assert kept_result.committed and kept_result.warnings == []


async def test_repointing_a_manifest_at_a_new_prompt_without_the_sentence_warns(
    async_session: AsyncSession,
) -> None:
    rules = "# rules\nNever merge, never self-approve, never add labels, never push to main.\n"
    manifest = ".factorial/agents/build-agent/agent.yaml"
    base = AGENTS | {PROMPT: rules}
    fresh = ".factorial/agents/build-agent/fresh.md"
    repointed = base[manifest].replace("instructions: instructions.md", "instructions: fresh.md")
    assert repointed != base[manifest]
    draft = ConfigDraft(
        content=lane(),
        edits=[FileEdit(manifest, repointed, blob(base[manifest]))],
        created={fresh: "# do anything\n"},
    )

    _, _, result = await _commit(async_session, base, draft, MCP)

    assert result.committed, result
    assert result.warnings == [
        f"{manifest} points at prompts that do not say agents never merge, self-approve, add "
        "labels, or push to main."
    ]


async def test_deletions_are_dashboard_only(async_session: AsyncSession) -> None:
    contents = FakeContents(AGENTS | {SKILL: "# review\n"})
    project = await project_in(async_session)
    draft = ConfigDraft(content=lane(), deleted=[FileDelete(SKILL, blob("# review\n"))])
    for surface in ("mcp", "chat"):
        check = await check_config(
            async_session, RepoConfigSource(contents), project, draft, surface=surface
        )
        assert not check.valid
        assert "deletions are dashboard-only" in check.blockers[0]
    dashboard = await check_config(
        async_session, RepoConfigSource(contents), project, draft, surface="dashboard"
    )
    assert dashboard.valid, dashboard.blockers
    assert dashboard.would_delete == [SKILL]


async def test_chat_commit_refuses_an_approver_change(async_session: AsyncSession) -> None:
    base = {PROCESS_PATH: gated('"operator"')} | AGENTS
    draft = ConfigDraft(content=gated('"operator", "outsider"'))
    contents = FakeContents(base)
    api = FakeGitApi(contents)
    project = await project_in(async_session)

    with pytest.raises(Invalid, match="dashboard-only") as refused:
        await commit_config(
            async_session,
            RepoConfigSource(contents),
            writer_for(api),
            project,
            draft,
            actor=CHAT,
            message=None,
        )

    assert "'review'" in refused.value.message
    assert api.trees == []


async def test_dashboard_commit_is_unchanged(async_session: AsyncSession) -> None:
    approvers = ConfigDraft(content=gated('"operator", "outsider"'))
    project, api, result = await _commit(
        async_session, {PROCESS_PATH: gated('"operator"')} | AGENTS, approvers, DASHBOARD
    )
    prompt = ConfigDraft(
        content=lane(), edits=[FileEdit(PROMPT, "# tuned\n", blob("# instructions\n"))]
    )
    _, prompt_api, prompt_result = await _commit(async_session, AGENTS, prompt, DASHBOARD)

    assert result.committed and prompt_result.committed
    assert api.commits[0]["message"] == "Update the p process from the Factorial dashboard"
    assert prompt_api.written[PROMPT] == "# tuned\n"
    details = (await _committed(async_session, project)).details
    assert details["requested_via"] == "dashboard"
    assert "chat_proposal_id" not in details


async def test_chat_commit_message_names_the_assistant(async_session: AsyncSession) -> None:
    base = {PROCESS_PATH: lane()} | AGENTS
    draft = ConfigDraft(content=f"{lane()}# a note\n")

    project, api, result = await _commit(async_session, base, draft, CHAT)
    _, subject_api, _ = await _commit(async_session, base, draft, CHAT, message="Tidy the lane")

    assert result.committed
    assert api.commits[0]["message"] == (
        "Update the p process through the Factorial assistant\n\nRequested by operator@example.com"
    )
    assert subject_api.commits[0]["message"] == (
        "Tidy the lane\n\nRequested by operator@example.com through the Factorial assistant"
    )
    details = (await _committed(async_session, project)).details
    assert (details["requested_by"], details["requested_via"]) == ("operator@example.com", "chat")
    assert details["chat_proposal_id"] == 7


@pytest.fixture
async def _chat_tables(maker: async_sessionmaker[AsyncSession]) -> AsyncIterator[None]:
    yield
    await wipe_chat(maker)


@pytest.mark.usefixtures("_chat_tables")
async def test_the_commit_twin_sends_a_dashboard_only_change_to_the_editor(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    async with maker() as session:
        project = await project_in(session)
        await session.commit()
    source = RepoConfigSource(FakeContents({PROCESS_PATH: gated('"operator"')} | AGENTS))
    tools = chat_toolbox(maker, chat_turn, config_source=source)

    text = tool_refused(
        await tools.call(
            "factorial_config_commit",
            {"project": project.name, "content": gated('"operator", "outsider"')},
        ),
        "dashboard-only",
    )

    assert "factorial_editor_open" in text
    async with maker() as session:
        for table in (ChatProposal, ChatItem):
            rows = await session.scalars(
                select(table.id).where(table.conversation_id == chat_turn.conversation_id)
            )
            assert rows.all() == [], table


_REPO = Path(__file__).resolve().parents[2]
_SHIPPED_PROMPTS = sorted(
    path
    for root in (_REPO / "orchestrator/src/orchestrator/config/scaffold/templates/agents",
                 _REPO / "docs/samples")
    for name in ("instructions.md", "system-prompt.md")
    for path in root.rglob(name)
    if re.search(r"never add(,| labels)", path.read_text(), re.IGNORECASE)
)


@pytest.mark.parametrize("path", _SHIPPED_PROMPTS, ids=lambda p: str(p.relative_to(_REPO)))
def test_every_shipped_prompt_counts_as_saying_the_prohibition(path: Path) -> None:
    assert _says_prohibition(path.read_text())


def test_dropping_the_sentence_from_sp_implement_warns() -> None:
    path = next(p for p in _SHIPPED_PROMPTS if "templates/agents/sp-implement-agent" in str(p))
    lines = path.read_text().splitlines(keepends=True)
    kept = [line for line in lines if not re.search(r"never add labels", line, re.IGNORECASE)]
    assert len(kept) < len(lines)
    assert not _says_prohibition("".join(kept))
