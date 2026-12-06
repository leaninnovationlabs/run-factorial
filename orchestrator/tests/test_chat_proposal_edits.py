"""Editing a pending proposal: the owner rewrites its text, the twin's own check runs again on
the edited values, and the card is redrawn, so Approve runs exactly what the card shows."""

from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.api.services.errors import Conflict, Invalid, NotFound
from orchestrator.assistant import proposals
from orchestrator.assistant.proposals import EXECUTORS, Expired
from orchestrator.db.models import ChatConversation, ChatProposal, ChatProposalStatus, Project
from orchestrator.events import EventType, append
from orchestrator.factorial import CONFIG_BRANCH, RepoConfigSource
from orchestrator.github.contents import ContentsNotFound
from orchestrator.mcp_server.chat import edits, twins
from orchestrator.mcp_server.chat.edits import EDITABLE, Moved
from orchestrator.mcp_server.context import McpDeps, ToolContext
from orchestrator.mcp_server.tools import ALL_TOOLS
from runtime.contract import IdleReason, ParkReason
from tests.api_harness import (
    DASHBOARD,
    EXAMPLE,
    SeededChatTurn,
    agent_files,
    chat_toolbox,
    client_for,
    mcp_deps_for,
    mcp_settings,
    port,
    seed_project,
    seed_running_chat,
    tool_data,
)
from tests.assistant_fakes import wipe_chat
from tests.reconcile_world import interactive_world, run_tick
from tests.test_chat_proposals import ME, _app, card_of, proposal_row
from tests.test_config_commits import (
    BASE_SHA,
    PROCESS_PATH,
    FakeContents,
    FakeGitApi,
    blob,
    lane,
    project_in,
    writer_for,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

TRACKER = ".factorial/.mcp.json"
TRACKER_JSON = (
    '{"mcpServers": {"tracker": {"type": "http", "url": "https://example.invalid/tracker", '
    '"factorial": {"required": false}}}}\n'
)
MOVED = (
    "The factorial branch moved since this card was drawn. Ask the assistant to draft it again."
)


@pytest.fixture(autouse=True)
async def _clean(maker: async_sessionmaker[AsyncSession]) -> AsyncIterator[None]:
    yield
    await wipe_chat(maker)


def _deps(
    maker: async_sessionmaker[AsyncSession], contents: FakeContents | None = None
) -> tuple[McpDeps, FakeGitApi | None]:
    """The ports a twin, an edit and an approve share; `contents` is the factorial branch."""
    deps = mcp_deps_for(
        mcp_settings(),
        maker,
        config_source=None if contents is None else RepoConfigSource(contents),
    )
    if contents is None:
        return deps, None
    api = FakeGitApi(contents)
    return replace(deps, commit_writer=port(writer_for(api))), api


async def _twin(
    maker: async_sessionmaker[AsyncSession],
    chat: SeededChatTurn,
    deps: McpDeps,
    tool: str,
    args: Mapping[str, Any],
) -> ChatProposal:
    out = tool_data(await chat_toolbox(maker, chat, deps=deps).call(tool, dict(args)))
    return await proposal_row(maker, out["proposal_id"])


async def _tc(session: AsyncSession, deps: McpDeps, proposal_id: int) -> ToolContext:
    return ToolContext(
        session=session,
        settings=deps.settings(),
        deps=deps,
        organization_id=await proposals.proposal_organization_id(session, proposal_id),
    )


async def _edit(
    maker: async_sessionmaker[AsyncSession],
    deps: McpDeps,
    proposal: ChatProposal,
    values: Mapping[str, str | None],
    *,
    caller: str,
    now: datetime | None = None,
) -> ChatProposal:
    async with maker() as session:
        return await edits.edit(
            session,
            proposal.id,
            caller=caller,
            values=values,
            tc=await _tc(session, deps, proposal.id),
            now=now or datetime.now(UTC),
        )


async def _editable(
    maker: async_sessionmaker[AsyncSession], proposal: ChatProposal, *, caller: str
) -> edits.EditableOut:
    async with maker() as session:
        return await edits.editable(session, proposal.id, caller=caller)


def _branch() -> FakeContents:
    return FakeContents(
        agent_files("plan-agent", "claude")
        | agent_files("build-agent", "claude")
        | {TRACKER: TRACKER_JSON}
    )


async def _config_proposal(
    maker: async_sessionmaker[AsyncSession], chat: SeededChatTurn
) -> tuple[ChatProposal, McpDeps, FakeGitApi]:
    """A config commit with its process file, one edit to a branch file and one catalog file
    taken as the catalog has it."""
    contents = _branch()
    deps, api = _deps(maker, contents)
    assert api is not None
    async with maker() as session:
        project = await project_in(session)
        await session.commit()
    proposal = await _twin(
        maker,
        chat,
        deps,
        "factorial_config_commit",
        {
            "project": project.name,
            "content": lane(),
            "files": [{"path": EXAMPLE, "body": None}],
            "edits": [
                {"path": TRACKER, "body": TRACKER_JSON + "  \n", "base_sha": blob(TRACKER_JSON)}
            ],
        },
    )
    return proposal, deps, api


async def _create_proposal(
    maker: async_sessionmaker[AsyncSession], chat: SeededChatTurn
) -> tuple[ChatProposal, McpDeps]:
    deps, _ = _deps(maker)
    async with maker() as session:
        project = await seed_project(session)
        await session.commit()
    proposal = await _twin(
        maker,
        chat,
        deps,
        "factorial_ticket_create",
        {"project": project.name, "title": "Add a page", "assignee": "octocat", "body": "Why."},
    )
    return proposal, deps


async def test_editable_lists_config_fields(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, _, _ = await _config_proposal(maker, chat_turn)

    out = await _editable(maker, proposal, caller=chat_turn.owner)

    assert (out.proposal_id, out.tool) == (proposal.id, "factorial_config_commit")
    assert [f.key for f in out.fields] == ["content", "message", "edits.0.body"]
    content, message, tracker = out.fields
    assert (content.label, content.kind, content.path) == ("Process file", "code", PROCESS_PATH)
    assert (content.value, content.nullable) == (lane(), False)
    assert (message.label, message.kind, message.value, message.nullable) == (
        "Commit message",
        "line",
        None,
        True,
    )
    assert message.max_length == 200
    assert (tracker.path, tracker.kind, tracker.value) == (TRACKER, "code", TRACKER_JSON + "  \n")


async def test_editable_is_owner_only(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, _ = await _create_proposal(maker, chat_turn)

    with pytest.raises(NotFound):
        await _editable(maker, proposal, caller="someone-else@example.com")


async def test_edit_config_rewrites_args_and_diff(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps, _ = await _config_proposal(maker, chat_turn)
    edited = lane().replace("name: p\n", "name: p\n# edited by the owner\n", 1)
    now = datetime.now(UTC)

    await _edit(maker, deps, proposal, {"content": edited}, caller=chat_turn.owner, now=now)

    row = await proposal_row(maker, proposal.id)
    assert row.args["content"] == edited
    assert row.args["expected_head"] == BASE_SHA
    assert row.args["edits"] == proposal.args["edits"]
    assert "+# edited by the owner\n" in row.preview["diff"]
    assert row.preview["edited"] == {
        "by": chat_turn.owner,
        "at": now.isoformat(),
        "fields": ["content"],
    }
    assert row.expires_at == proposal.expires_at
    assert (await card_of(maker, proposal))["preview"] == row.preview

    await _edit(maker, deps, proposal, {"message": "Note it"}, caller=chat_turn.owner, now=now)

    row = await proposal_row(maker, proposal.id)
    assert (row.args["content"], row.args["message"]) == (edited, "Note it")
    assert row.preview["edited"]["fields"] == ["content", "message"]


async def test_edit_of_a_drafted_file_and_the_message_redraws_the_card(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    deps, _ = _deps(maker, _branch())
    async with maker() as session:
        project = await project_in(session)
        await session.commit()
    proposal = await _twin(
        maker,
        chat_turn,
        deps,
        "factorial_config_commit",
        {"project": project.name, "content": lane(), "files": [{"path": EXAMPLE, "body": "# a\n"}]},
    )

    await _edit(
        maker,
        deps,
        proposal,
        {"files.0.body": "# tuned by the owner\n", "message": "Add the docs example"},
        caller=chat_turn.owner,
    )

    row = await proposal_row(maker, proposal.id)
    assert "+# tuned by the owner\n" in row.preview["diff"]
    assert "+# a\n" not in row.preview["diff"]
    assert row.preview["message"] == "Add the docs example"


async def test_edit_of_a_created_file_redraws_the_card(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    deps, _ = _deps(maker, _branch())
    async with maker() as session:
        project = await project_in(session)
        await session.commit()
    created = ".factorial/skills/notes/SKILL.md"
    proposal = await _twin(
        maker,
        chat_turn,
        deps,
        "factorial_config_commit",
        {
            "project": project.name,
            "content": lane(),
            "create": [{"path": created, "body": "# a\n"}],
        },
    )

    await _edit(maker, deps, proposal, {"create.0.body": "# tuned\n"}, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert row.args["create"] == [{"path": created, "body": "# tuned\n"}]
    assert "+# tuned\n" in row.preview["diff"]


async def test_edit_then_approve_runs_the_edit(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps, api = await _config_proposal(maker, chat_turn)
    edited = lane().replace("name: p\n", "name: p\n# edited by the owner\n", 1)
    tuned = TRACKER_JSON + "    \n"
    await _edit(
        maker,
        deps,
        proposal,
        {"content": edited, "edits.0.body": tuned},
        caller=chat_turn.owner,
    )

    async with maker() as session:
        done = await proposals.approve(
            session,
            proposal.id,
            caller=chat_turn.owner,
            tc=await _tc(session, deps, proposal.id),
            now=datetime.now(UTC),
        )

    assert done.status == ChatProposalStatus.SUCCEEDED, done.result
    assert (api.written[PROCESS_PATH], api.written[TRACKER]) == (edited, tuned)


async def test_edit_after_branch_moved_is_refused(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    """Someone committed to the factorial branch after the card was drawn. Its diff and the head
    Approve checks would both be redrawn against their commit, so the edit is refused instead."""
    proposal, deps, api = await _config_proposal(maker, chat_turn)
    theirs = "d" * 40
    api.contents.files[theirs] = dict(api.contents.files[BASE_SHA])
    api.contents.head = theirs
    async with maker() as session:
        project = await session.scalar(
            select(Project).where(Project.name == proposal.args["project"])
        )
        assert project is not None
        await append(
            session,
            type=EventType.CONFIG_COMMITTED,
            project_id=project.id,
            branch=CONFIG_BRANCH,
            sha=theirs,
        )
        await session.commit()

    with pytest.raises(Moved, match=re.escape(MOVED)):
        await _edit(maker, deps, proposal, {"message": "Later"}, caller=chat_turn.owner)

    assert issubclass(Moved, Conflict)
    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def _move_branch(
    maker: async_sessionmaker[AsyncSession],
    api: FakeGitApi,
    proposal: ChatProposal,
    files: Mapping[str, str],
    *,
    vouched: bool,
) -> None:
    """Someone else's commit at the factorial branch's head; `vouched` records it as one this
    install wrote."""
    theirs = "d" * 40
    api.contents.files[theirs] = api.contents.files[BASE_SHA] | dict(files)
    api.contents.head = theirs
    if not vouched:
        return
    async with maker() as session:
        project = await session.scalar(
            select(Project).where(Project.name == proposal.args["project"])
        )
        assert project is not None
        await append(
            session,
            type=EventType.CONFIG_COMMITTED,
            project_id=project.id,
            branch=CONFIG_BRANCH,
            sha=theirs,
        )
        await session.commit()


@pytest.mark.parametrize(
    ("files", "vouched"),
    [({TRACKER: TRACKER_JSON + "      \n"}, True), ({}, False)],
    ids=["file-changed", "unknown-head"],
)
async def test_edit_after_branch_moved_and_file_changed_is_moved(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    files: dict[str, str],
    vouched: bool,
) -> None:
    """The move makes the twin's check refuse on its own (the edited file's base changed, or the
    head is one this install does not vouch for). The person still hears that the branch moved,
    not the refusal the move caused."""
    proposal, deps, api = await _config_proposal(maker, chat_turn)
    await _move_branch(maker, api, proposal, files, vouched=vouched)

    with pytest.raises(Moved, match=re.escape(MOVED)):
        await _edit(maker, deps, proposal, {"message": "Later"}, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)
    assert (api.trees, api.commits, api.refs) == ([], [], [])


_VALID = TRACKER_JSON + "        \n"


@pytest.mark.parametrize(
    ("values", "says"),
    [
        ({"project": "x"}, "project cannot be edited."),
        ({"expected_head": "b" * 40}, "expected_head cannot be edited."),
        ({"edits": None}, "edits cannot be edited."),
        ({"files.0.body": _VALID}, "files.0.body cannot be edited."),
        ({"edits.5.body": _VALID}, "edits.5.body cannot be edited."),
        ({"edits.00.body": _VALID}, "edits.00.body cannot be edited."),
        ({"edits.\u0660.body": _VALID}, "edits.\u0660.body cannot be edited."),
        ({"edits.0.path": ".factorial/other.json"}, "edits.0.path cannot be edited."),
        ({"content": None}, "Process file cannot be empty."),
    ],
    ids=[
        "project",
        "expected_head",
        "edits",
        "null-file-body",
        "no-such-entry",
        "leading-zero",
        "arabic-zero",
        "entry-path",
        "null-content",
    ],
)
async def test_edit_refuses_locked_and_unknown_keys(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    values: dict[str, str | None],
    says: str,
) -> None:
    """A key that names no editable text is refused before the check runs, even one that would
    alias an editable entry (a leading zero, a non-ASCII digit)."""
    proposal, deps, _ = await _config_proposal(maker, chat_turn)

    with pytest.raises(Invalid, match=f"^{re.escape(says)}$"):
        await _edit(maker, deps, proposal, values, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def test_edit_refuses_the_idempotency_key(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps = await _create_proposal(maker, chat_turn)

    with pytest.raises(Invalid, match="idempotency_key cannot be edited"):
        await _edit(maker, deps, proposal, {"idempotency_key": "k"}, caller=chat_turn.owner)

    assert (await proposal_row(maker, proposal.id)).args == proposal.args


@pytest.mark.parametrize(
    ("values", "says"),
    [
        ({"title": "\n"}, "Title must be one line"),
        ({"title": "two\nlines"}, "Title must be one line"),
        ({"title": ""}, "Title cannot be empty."),
        ({"title": "x" * 257}, "Title is longer than 256 characters."),
        ({"body": "x" * 60_001}, "Description is longer than 60,000 characters."),
        ({"body": None}, "Description cannot be empty."),
        ({"assignee": "no one"}, "Assignee must be a login"),
    ],
    ids=["newline", "two-lines", "empty-title", "long-title", "long-body", "null-body", "login"],
)
async def test_edit_refuses_values_the_tool_refuses(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    values: dict[str, str | None],
    says: str,
) -> None:
    """In the person's words, by the field's label: never the tool's regex."""
    proposal, deps = await _create_proposal(maker, chat_turn)

    with pytest.raises(Invalid, match=f"^{re.escape(says)}"):
        await _edit(maker, deps, proposal, values, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def test_edit_that_fails_its_precheck_writes_nothing(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps, _ = await _config_proposal(maker, chat_turn)

    with pytest.raises(Invalid, match="does not parse"):
        await _edit(maker, deps, proposal, {"content": "kind: ["}, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)
    assert (await card_of(maker, proposal))["preview"] == proposal.preview


def _wrap_check(monkeypatch: pytest.MonkeyPatch, tool: str, after: Any) -> None:
    """The twin's check, then `after(args)`, as though it ran while the forge answered."""
    real = edits.PRECHECKS[tool]

    async def check(tc: ToolContext, args: Mapping[str, Any]) -> Any:
        checked = await real(tc, args)
        await after(args)
        return checked

    monkeypatch.setattr(edits, "PRECHECKS", dict(edits.PRECHECKS) | {tool: check})


async def test_edit_refuses_when_the_proposal_changed_while_its_check_ran(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another edit lands while this one's check reads the forge. Writing this one over it would
    replace arguments the person never saw checked, so it is refused and theirs stands."""
    proposal, deps = await _create_proposal(maker, chat_turn)

    async def theirs(_: Mapping[str, Any]) -> None:
        async with maker() as other:
            await other.execute(text("SET LOCAL lock_timeout = '2s'"))
            row = await other.get_one(ChatProposal, proposal.id)
            row.args = row.args | {"title": "Theirs"}
            await other.commit()

    _wrap_check(monkeypatch, "factorial_ticket_create", theirs)

    with pytest.raises(
        Conflict,
        match=re.escape(
            f"Proposal P{proposal.id} changed while this edit was checked. Open Edit again."
        ),
    ):
        await _edit(maker, deps, proposal, {"title": "Mine"}, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args | {"title": "Theirs"}, proposal.preview)
    assert (await card_of(maker, proposal))["preview"] == proposal.preview


async def test_the_check_runs_with_no_lock_held(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every item write and turn claim of the conversation waits on its lock, so the check's
    forge reads must not hold it, nor the proposal's, even when the check then refuses."""
    proposal, deps = await _create_proposal(maker, chat_turn)
    locked: list[str] = []

    async def lock_both(_: Mapping[str, Any]) -> None:
        async with maker() as other:
            for model, row_id in (
                (ChatConversation, proposal.conversation_id),
                (ChatProposal, proposal.id),
            ):
                await other.execute(
                    select(model.id).where(model.id == row_id).with_for_update(nowait=True)
                )
                locked.append(model.__tablename__)
            await other.rollback()
        raise Invalid("The forge refused.")

    _wrap_check(monkeypatch, "factorial_ticket_create", lock_both)

    with pytest.raises(Invalid, match=r"^The forge refused\.$"):
        await _edit(maker, deps, proposal, {"title": "Mine"}, caller=chat_turn.owner)

    assert locked == [ChatConversation.__tablename__, ChatProposal.__tablename__]
    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def test_a_project_the_check_no_longer_finds_refuses_the_edit(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    """The proposal is there; its project was renamed. A NotFound would read as no such
    proposal."""
    proposal, deps = await _create_proposal(maker, chat_turn)
    async with maker() as session:
        project = await session.scalar(
            select(Project).where(Project.name == proposal.args["project"])
        )
        assert project is not None
        project.name = f"{project.name}-renamed"
        await session.commit()

    with pytest.raises(Invalid) as refused:
        await _edit(maker, deps, proposal, {"title": "Mine"}, caller=chat_turn.owner)

    assert not isinstance(refused.value, NotFound)
    assert refused.value.message == (
        f"No project is named {proposal.args['project']} or reads issues from it."
    )
    assert (await proposal_row(maker, proposal.id)).args == proposal.args


async def test_a_file_the_check_cannot_find_refuses_the_edit(
    maker: async_sessionmaker[AsyncSession],
    chat_turn: SeededChatTurn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forge lookup that fails after the config check, as the diff reads the base, is a
    refusal in its words, never a 500."""
    proposal, deps, _ = await _config_proposal(maker, chat_turn)

    async def gone(*_: Any) -> str:
        raise ContentsNotFound(f"acme/api:{TRACKER}@{BASE_SHA}")

    monkeypatch.setattr(twins, "_diff", gone)

    with pytest.raises(Invalid) as refused:
        await _edit(maker, deps, proposal, {"message": "Later"}, caller=chat_turn.owner)
    assert refused.value.message == "A file this change reads is no longer on the factorial branch."
    assert refused.value.hint == "Ask the assistant to draft it again."

    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def test_edit_expired_or_decided(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    stale, deps = await _create_proposal(maker, chat_turn)
    with pytest.raises(Expired):
        await _edit(
            maker,
            deps,
            stale,
            {"title": "Later"},
            caller=chat_turn.owner,
            now=stale.expires_at + timedelta(seconds=1),
        )
    assert (await proposal_row(maker, stale.id)).status == ChatProposalStatus.EXPIRED

    declined, deps = await _create_proposal(maker, chat_turn)
    async with maker() as session:
        await proposals.decline(session, declined.id, caller=chat_turn.owner, now=datetime.now(UTC))
    with pytest.raises(Conflict, match="already declined"):
        await _edit(maker, deps, declined, {"title": "Later"}, caller=chat_turn.owner)
    assert (await proposal_row(maker, declined.id)).args == declined.args


async def test_edit_by_anyone_else_reads_as_missing(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps = await _create_proposal(maker, chat_turn)

    with pytest.raises(NotFound):
        await _edit(maker, deps, proposal, {"title": "Mine"}, caller="someone-else@example.com")

    assert (await proposal_row(maker, proposal.id)).args == proposal.args


async def test_edit_resume_answer(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    world, adapter = await interactive_world(maker)
    await run_tick(world)
    adapter.go_idle(IdleReason.QUESTION, since=world.clock.now, question="Which table?")
    await run_tick(world)
    world.clock.advance(timedelta(minutes=10))
    await run_tick(world)
    assert adapter.interrupt_reasons == [ParkReason.IDLE]
    deps, _ = _deps(maker)
    proposal = await _twin(
        maker,
        chat_turn,
        deps,
        "factorial_ticket_resume",
        {"ticket": f"id:{world.ticket_id}", "answer": "the users table"},
    )

    out = await _editable(maker, proposal, caller=chat_turn.owner)
    assert [(f.key, f.label, f.kind, f.nullable) for f in out.fields] == [
        ("answer", "Answer", "text", True)
    ]
    with pytest.raises(Invalid, match=r"^Answer is longer than 8,000 characters\.$"):
        await _edit(maker, deps, proposal, {"answer": "x" * 8001}, caller=chat_turn.owner)
    await _edit(maker, deps, proposal, {"answer": "the orders table"}, caller=chat_turn.owner)

    row = await proposal_row(maker, proposal.id)
    assert row.args["answer"] == row.preview["answer"] == "the orders table"
    assert row.args["ticket"] == f"id:{world.ticket_id}"
    assert row.preview["edited"]["fields"] == ["answer"]


async def test_edit_create_title_body(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn
) -> None:
    proposal, deps = await _create_proposal(maker, chat_turn)

    out = await _editable(maker, proposal, caller=chat_turn.owner)
    assert [(f.key, f.label, f.kind) for f in out.fields] == [
        ("title", "Title", "line"),
        ("body", "Description", "text"),
        ("assignee", "Assignee", "line"),
        ("process", "Process", "line"),
    ]
    await _edit(
        maker,
        deps,
        proposal,
        {"title": "Add the orders page", "body": "Because."},
        caller=chat_turn.owner,
    )

    row = await proposal_row(maker, proposal.id)
    assert (row.args["title"], row.args["body"]) == ("Add the orders page", "Because.")
    assert (row.preview["title"], row.preview["body"]) == ("Add the orders page", "Because.")
    assert row.args["project"] == proposal.args["project"]
    assert row.preview["edited"]["fields"] == ["body", "title"]
    card = await card_of(maker, proposal)
    assert card["preview"]["title"] == "Add the orders page"


async def test_every_editable_key_is_a_parameter_of_its_executor() -> None:
    """Approve runs `EXECUTORS[tool](tc, actor, **args)`, and the MCP tool's own signature is
    what an edit validates against: a key either side lacks would never reach the write."""
    tools = {spec.name: spec for spec in ALL_TOOLS}
    for tool, keys in EDITABLE.items():
        assert keys <= set(inspect.signature(EXECUTORS[tool]).parameters), tool
        assert keys <= set(inspect.signature(tools[tool].fn).parameters), tool


# --- the routes ---------------------------------------------------------------


@pytest.fixture
async def mine(maker: async_sessionmaker[AsyncSession]) -> SeededChatTurn:
    """A conversation the bearer token owns."""
    async with maker() as session:
        seeded = await seed_running_chat(session, owner=ME)
        await session.commit()
    return seeded


def _edit_url(proposal: ChatProposal) -> str:
    return f"/api/assistant/proposals/{proposal.id}/edit"


def _editable_url(proposal: ChatProposal) -> str:
    return f"/api/assistant/proposals/{proposal.id}/editable"


async def test_edit_route_rewrites_the_args(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    proposal, _ = await _create_proposal(maker, mine)
    app, _ = _app(maker)

    async with client_for(app) as client:
        r = await client.post(
            _edit_url(proposal),
            json={"values": {"title": "Add the orders page"}},
            headers=auth | DASHBOARD,
        )

    assert r.status_code == 200, r.text
    assert r.json() == {
        "proposal_id": proposal.id,
        "status": "pending",
        "card_item_id": proposal.item_id,
        "result": None,
    }
    row = await proposal_row(maker, proposal.id)
    assert row.args["title"] == row.preview["title"] == "Add the orders page"
    assert row.preview["edited"]["fields"] == ["title"]


async def test_edit_route_needs_the_dashboard_origin(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    proposal, _ = await _create_proposal(maker, mine)
    app, _ = _app(maker)

    async with client_for(app) as client:
        for headers in (auth, auth | {"Origin": "https://evil.example"}):
            r = await client.post(
                _edit_url(proposal), json={"values": {"title": "Theirs"}}, headers=headers
            )
            assert r.status_code == 403, headers

    assert (await proposal_row(maker, proposal.id)).args == proposal.args


async def test_edit_routes_read_anyone_else_s_proposal_as_missing(
    maker: async_sessionmaker[AsyncSession], chat_turn: SeededChatTurn, auth: dict[str, str]
) -> None:
    theirs, _ = await _create_proposal(maker, chat_turn)
    app, _ = _app(maker)

    async with client_for(app) as client:
        edit = await client.post(
            _edit_url(theirs), json={"values": {"title": "Mine"}}, headers=auth | DASHBOARD
        )
        read = await client.get(_editable_url(theirs), headers=auth)
        missing = await client.get("/api/assistant/proposals/999999999/editable", headers=auth)

    assert (edit.status_code, read.status_code, missing.status_code) == (404, 404, 404)
    assert (await proposal_row(maker, theirs.id)).args == theirs.args


async def test_editable_route_lists_the_fields(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    proposal, _ = await _create_proposal(maker, mine)
    app, _ = _app(maker)

    async with client_for(app) as client:
        r = await client.get(_editable_url(proposal), headers=auth)

    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["proposal_id"], out["tool"]) == (proposal.id, "factorial_ticket_create")
    assert [(f["key"], f["value"]) for f in out["fields"]] == [
        ("title", "Add a page"),
        ("body", "Why."),
        ("assignee", "octocat"),
        ("process", None),
    ]


async def test_edit_route_after_branch_moved_is_proposal_moved(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    """`Moved` is a `Conflict`: the route must not answer it as an already decided proposal."""
    proposal, _, api = await _config_proposal(maker, mine)
    await _move_branch(maker, api, proposal, {}, vouched=True)
    app, _ = _app(maker, config=api.contents)

    async with client_for(app) as client:
        r = await client.post(
            _edit_url(proposal), json={"values": {"message": "Later"}}, headers=auth | DASHBOARD
        )

    assert r.status_code == 409, r.text
    assert r.json() == {"code": "proposal_moved", "detail": MOVED}
    row = await proposal_row(maker, proposal.id)
    assert (row.args, row.preview) == (proposal.args, proposal.preview)


async def test_edit_route_refuses_an_invalid_value(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    proposal, _ = await _create_proposal(maker, mine)
    app, _ = _app(maker)

    async with client_for(app) as client:
        r = await client.post(
            _edit_url(proposal),
            json={"values": {"title": "two\nlines"}},
            headers=auth | DASHBOARD,
        )

    assert r.status_code == 422, r.text
    assert r.json() == {
        "code": "proposal_invalid",
        "detail": "Title must be one line, not blank, with no control characters.",
    }
    assert (await proposal_row(maker, proposal.id)).args == proposal.args


async def test_edit_route_on_a_decided_or_expired_proposal(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    declined, _ = await _create_proposal(maker, mine)
    async with maker() as session:
        await proposals.decline(session, declined.id, caller=ME, now=datetime.now(UTC))
    stale, _ = await _create_proposal(maker, mine)
    async with maker() as session:
        row = await session.get_one(ChatProposal, stale.id)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    app, _ = _app(maker)

    async with client_for(app) as client:
        decided = await client.post(
            _edit_url(declined), json={"values": {"title": "Later"}}, headers=auth | DASHBOARD
        )
        expired = await client.post(
            _edit_url(stale), json={"values": {"title": "Later"}}, headers=auth | DASHBOARD
        )

    assert (decided.status_code, decided.json()["code"]) == (409, "proposal_decided")
    assert (expired.status_code, expired.json()["code"]) == (410, "proposal_expired")


async def test_edit_route_gives_a_refusal_s_hint_and_file(
    maker: async_sessionmaker[AsyncSession],
    mine: SeededChatTurn,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ActionError shows `hint` beside `detail`, as for any other refusal in the app."""
    proposal, _ = await _create_proposal(maker, mine)

    async def refuse(_: Mapping[str, Any]) -> None:
        raise Invalid("The file does not parse.", hint="Fix line 3.", path=TRACKER)

    _wrap_check(monkeypatch, "factorial_ticket_create", refuse)
    app, _ = _app(maker)

    async with client_for(app) as client:
        r = await client.post(
            _edit_url(proposal), json={"values": {"title": "Mine"}}, headers=auth | DASHBOARD
        )

    assert r.status_code == 422, r.text
    assert r.json() == {
        "code": "proposal_invalid",
        "detail": f"{TRACKER}: The file does not parse.",
        "hint": "Fix line 3.",
        "path": TRACKER,
    }


async def test_edit_route_on_a_renamed_project_is_invalid_not_missing(
    maker: async_sessionmaker[AsyncSession], mine: SeededChatTurn, auth: dict[str, str]
) -> None:
    proposal, _ = await _create_proposal(maker, mine)
    async with maker() as session:
        project = await session.scalar(
            select(Project).where(Project.name == proposal.args["project"])
        )
        assert project is not None
        project.name = f"{project.name}-renamed"
        await session.commit()
    app, _ = _app(maker)

    async with client_for(app) as client:
        r = await client.post(
            _edit_url(proposal), json={"values": {"title": "Mine"}}, headers=auth | DASHBOARD
        )

    assert r.status_code == 422, r.text
    assert r.json()["code"] == "proposal_invalid"
    assert r.json()["detail"].startswith(f"No project is named {proposal.args['project']}")
