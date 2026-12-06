"""The owner's edit to a pending proposal: its text, rewritten before Approve (design.md §7.18).

Approve runs the stored arguments, never the card, so an edit replaces them only after the
twin's own check (`twins.PRECHECKS`) passes on the edited values, and redraws the card from that
check. The check runs before the conversation-then-proposal lock is taken, and the write then
replaces only the arguments the check started from. Only the text a person would reword is
editable; the project, the ticket and whatever the twin pinned stay as drawn. A pinned value the
check now draws differently means the target moved, and the edit is refused; so does a refusal
from the check once the pinned head has moved, since the move caused it.
"""

from __future__ import annotations

import copy
import inspect
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final, Literal

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo
from pydantic_core import to_jsonable_python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.services.errors import Conflict, Invalid, NotFound, ServiceError
from orchestrator.api.services.refs import resolve_project
from orchestrator.assistant.proposals import decidable, redraw
from orchestrator.db.base import JsonDict
from orchestrator.db.models import ChatConversation, ChatProposal, ChatProposalStatus
from orchestrator.github.contents import ContentsNotFound
from orchestrator.mcp_server.chat.twins import PRECHECKS, Checked
from orchestrator.mcp_server.context import ToolContext
from orchestrator.mcp_server.tools import ALL_TOOLS
from orchestrator.mcp_server.tools.config import (
    CreatedFileIn,
    FileEditIn,
    NewFileIn,
    forge_config_source,
)

__all__ = ["EDITABLE", "EditableField", "EditableOut", "Moved", "edit", "editable"]

Kind = Literal["line", "text", "code"]


@dataclass(frozen=True, slots=True)
class _Field:
    label: str
    kind: Kind
    nullable: bool
    #: What the tool's `pattern` asks for, in the person's words.
    shape: str | None = None


#: Each editable tool's fields, in the order the card's form lists them.
_FIELDS: Final[Mapping[str, Mapping[str, _Field]]] = MappingProxyType(
    {
        "factorial_config_commit": {
            "content": _Field("Process file", "code", nullable=False),
            "message": _Field("Commit message", "line", nullable=True),
            "edits": _Field("", "code", nullable=False),
            "files": _Field("", "code", nullable=False),
            "create": _Field("", "code", nullable=False),
        },
        "factorial_ticket_create": {
            "title": _Field(
                "Title",
                "line",
                nullable=False,
                shape="must be one line, not blank, with no control characters",
            ),
            "body": _Field("Description", "text", nullable=False),
            "assignee": _Field(
                "Assignee",
                "line",
                nullable=False,
                shape="must be a login: letters, digits, '.', '_' or '-', starting with a letter "
                "or digit",
            ),
            "process": _Field("Process", "line", nullable=True),
        },
        "factorial_ticket_resume": {"answer": _Field("Answer", "text", nullable=True)},
    }
)

#: The top-level arguments an edit may touch. A list's entries are edited one body at a time,
#: as `edits.<i>.body`, `files.<i>.body` or `create.<i>.body`.
EDITABLE: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {tool: frozenset(fields) for tool, fields in _FIELDS.items()}
)

_ENTRIES: Final[Mapping[str, type[BaseModel]]] = MappingProxyType(
    {"edits": FileEditIn, "files": NewFileIn, "create": CreatedFileIn}
)
#: ASCII digits, no leading zero: `edits.00.body` must not alias `edits.0.body`.
_ENTRY_KEY: Final = re.compile(r"(edits|files|create)\.(0|[1-9][0-9]*)\.body")
_NO_SUCH: Final = "No such proposal."
_MOVED: Final = (
    "The factorial branch moved since this card was drawn. Ask the assistant to draft it again."
)
_TOOLS: Final = {spec.name: spec for spec in ALL_TOOLS}


class Moved(Conflict):
    """What the twin pinned when it drew the card is no longer what its check finds."""


class EditableField(BaseModel):
    key: str
    label: str
    kind: Kind
    value: str | None
    #: The file a `code` field holds.
    path: str | None = None
    nullable: bool
    max_length: int | None


class EditableOut(BaseModel):
    proposal_id: int
    tool: str
    fields: list[EditableField]


def _parameters(tool: str) -> Mapping[str, inspect.Parameter]:
    """The MCP tool's own arguments, annotations evaluated, as its twin binds them."""
    signature = inspect.signature(_TOOLS[tool].fn, eval_str=True)
    return {name: p for name, p in signature.parameters.items() if name != "tc"}


def _max_length(info: FieldInfo) -> int | None:
    return next(
        (limit for limit in (getattr(m, "max_length", None) for m in info.metadata) if limit),
        None,
    )


def _entry(tool: str, key: str, args: Mapping[str, Any]) -> tuple[str, int] | None:
    """`(list, index)` for an editable list entry's body; None when `key` names none. An entry
    whose body is null takes the catalog's, so it has no text to edit."""
    match = _ENTRY_KEY.fullmatch(key)
    if match is None or match[1] not in EDITABLE.get(tool, ()):
        return None
    entries, index = args.get(match[1]), int(match[2])
    if not isinstance(entries, list) or index >= len(entries):
        return None
    entry = entries[index]
    if not isinstance(entry, dict) or entry.get("body") is None:
        return None
    return match[1], index


def _fields(proposal: ChatProposal) -> list[EditableField]:
    fields = _FIELDS.get(proposal.tool)
    if fields is None:
        return []
    parameters = _parameters(proposal.tool)
    args = proposal.args
    process_file = next(
        (
            write["path"]
            for write in proposal.preview.get("would_write", ())
            if write.get("origin") == "process"
        ),
        None,
    )
    out: list[EditableField] = []
    for name, field in fields.items():
        if name in _ENTRIES:
            body = _ENTRIES[name].model_fields["body"]
            for index, entry in enumerate(args.get(name) or ()):
                if _entry(proposal.tool, f"{name}.{index}.body", args) is None:
                    continue
                out.append(
                    EditableField(
                        key=f"{name}.{index}.body",
                        label=entry["path"],
                        kind=field.kind,
                        value=entry["body"],
                        path=entry["path"],
                        nullable=field.nullable,
                        max_length=_max_length(body),
                    )
                )
            continue
        out.append(
            EditableField(
                key=name,
                label=field.label,
                kind=field.kind,
                value=args.get(name),
                path=process_file if name == "content" else None,
                nullable=field.nullable,
                max_length=_max_length(FieldInfo.from_annotation(parameters[name].annotation)),
            )
        )
    return out


async def editable(session: AsyncSession, proposal_id: int, *, caller: str) -> EditableOut:
    """What the owner may edit, in any status, so a decided card can say why it cannot be.
    Anyone else's proposal reads as missing."""
    found = (
        await session.execute(
            select(ChatProposal, ChatConversation.owner)
            .join(ChatConversation, ChatConversation.id == ChatProposal.conversation_id)
            .where(ChatProposal.id == proposal_id)
        )
    ).one_or_none()
    if found is None or found[1] != caller:
        raise NotFound(_NO_SUCH)
    proposal: ChatProposal = found[0]
    return EditableOut(proposal_id=proposal.id, tool=proposal.tool, fields=_fields(proposal))


def _apply(proposal: ChatProposal, values: Mapping[str, str | None]) -> dict[str, Any]:
    """The stored arguments with `values` in place, refusing any key that is not editable text."""
    if not values:
        raise Invalid("Name a field to edit.")
    fields = _FIELDS.get(proposal.tool, {})
    merged = copy.deepcopy(proposal.args)
    for key, value in values.items():
        entry = _entry(proposal.tool, key, merged)
        if entry is None and (key not in fields or key in _ENTRIES):
            raise Invalid(f"{key} cannot be edited.")
        field = fields[entry[0] if entry else key]
        if value is None and not field.nullable:
            raise Invalid(f"{_label(proposal.tool, merged, key)} cannot be empty.")
        if entry is None:
            merged[key] = value
        else:
            merged[entry[0]][entry[1]]["body"] = value
    return merged


def _label(tool: str, merged: Mapping[str, Any], key: str) -> str:
    """The field's label as `editable` gives it: a list entry's is its file's path."""
    entry = _entry(tool, key, merged)
    if entry is not None:
        return merged[entry[0]][entry[1]]["path"]
    field = _FIELDS.get(tool, {}).get(key)
    return field.label if field is not None and field.label else key


def _sentence(tool: str, merged: Mapping[str, Any], name: str, error: Any) -> str:
    """A refused value in the person's words, by its field's label; any refusal the card cannot
    produce keeps pydantic's own words."""
    key = ".".join(str(part) for part in (name, *error["loc"]))
    label = _label(tool, merged, key)
    field = _FIELDS.get(tool, {}).get(key)
    ctx = error.get("ctx") or {}
    kind = error["type"]
    if kind == "string_pattern_mismatch" and field is not None and field.shape:
        return f"{label} {field.shape}."
    if kind == "string_too_long":
        return f"{label} is longer than {ctx['max_length']:,} characters."
    if kind == "string_too_short" and ctx.get("min_length") == 1:
        return f"{label} cannot be empty."
    if kind == "string_too_short":
        return f"{label} is shorter than {ctx['min_length']:,} characters."
    if kind == "missing" or error.get("input", "") is None:
        return f"{label} cannot be empty."
    return f"{key}: {error['msg']}."


def _typed(tool: str, merged: Mapping[str, Any]) -> dict[str, Any]:
    """The tool's arguments as its twin received them, under the tool's own limits."""
    typed: dict[str, Any] = {}
    for name, parameter in _parameters(tool).items():
        if name not in merged:
            continue
        try:
            typed[name] = TypeAdapter(parameter.annotation).validate_python(merged[name])
        except ValidationError as exc:
            raise Invalid(_sentence(tool, merged, name, exc.errors()[0])) from None
    return typed


async def _config_head(tc: ToolContext, args: Mapping[str, Any]) -> JsonDict:
    target = await resolve_project(tc.session, tc.organization_id, args["project"])
    source = await forge_config_source(tc, target)
    return {"expected_head": await source.resolve_ref(target.github_repo, None)}


#: A pinning tool's pins as they stand now, read without its check. The check refuses on its
#: own once the branch moves (an edited file's base changed, a head this install does not
#: vouch for), and that refusal must still read as the move.
_PINS_NOW: Final[
    Mapping[str, Callable[[ToolContext, Mapping[str, Any]], Awaitable[JsonDict]]]
] = MappingProxyType({"factorial_config_commit": _config_head})


def _differs(stored: Mapping[str, Any], pinned: Mapping[str, Any]) -> bool:
    return any(stored.get(k) != v for k, v in to_jsonable_python(pinned).items())


async def _moved_now(tc: ToolContext, proposal: ChatProposal) -> bool:
    pins_now = _PINS_NOW.get(proposal.tool)
    if pins_now is None:
        return False
    try:
        return _differs(proposal.args, await pins_now(tc, proposal.args))
    except (ServiceError, ContentsNotFound):
        # No head to compare: the check's own refusal says more.
        return False


async def _pending(
    session: AsyncSession, proposal_id: int, *, caller: str, now: datetime
) -> ChatProposal:
    """The caller's pending proposal, read without a lock. Anything else is refused by
    `decidable`, so the edit refuses as Approve does."""
    found = (
        await session.execute(
            select(ChatProposal, ChatConversation.owner)
            .join(ChatConversation, ChatConversation.id == ChatProposal.conversation_id)
            .where(ChatProposal.id == proposal_id)
        )
    ).one_or_none()
    if (
        found is not None
        and found[1] == caller
        and found[0].status == ChatProposalStatus.PENDING
        and found[0].expires_at > now
    ):
        return found[0]
    return await decidable(session, proposal_id, caller=caller, now=now)


async def _check(tc: ToolContext, proposal: ChatProposal, typed: Mapping[str, Any]) -> Checked:
    """The twin's check, its refusals as an edit's: a project or ticket it no longer finds is a
    refusal of the edit, not a missing proposal."""
    try:
        return await PRECHECKS[proposal.tool](tc, typed)
    except (ServiceError, ContentsNotFound) as exc:
        if await _moved_now(tc, proposal):
            raise Moved(_MOVED) from exc
        if isinstance(exc, NotFound):
            raise Invalid(
                exc.message, hint=exc.hint, candidates=exc.candidates, path=exc.path
            ) from exc
        if isinstance(exc, ContentsNotFound):
            raise Invalid(
                "A file this change reads is no longer on the factorial branch.",
                hint="Ask the assistant to draft it again.",
            ) from exc
        raise


async def edit(
    session: AsyncSession,
    proposal_id: int,
    *,
    caller: str,
    values: Mapping[str, str | None],
    tc: ToolContext,
    now: datetime,
) -> ChatProposal:
    """Replace the pending proposal's text with `values` once its twin's check passes on them,
    and redraw the card; `tc.session` is `session`. A refusal writes nothing. The edit does
    not extend the proposal's time. The check's forge reads run before any lock: every item
    write, turn claim and queued message of the conversation waits on its lock, so a slow forge
    would stall a live turn. The write then takes the lock and goes ahead only if the arguments
    are still the ones the check started from, so an Approve or another edit in between wins."""
    if tc.session is not session:
        raise ValueError("the check must read on the session the edit commits")
    proposal = await _pending(session, proposal_id, caller=caller, now=now)
    started = copy.deepcopy(proposal.args)
    # Ends the read, and any lock `_pending` took, before the check's forge IO.
    await session.commit()
    try:
        merged = _apply(proposal, values)
        typed = _typed(proposal.tool, merged)
        # `typed` holds the tool's own arguments only: the precheck never sees a pinned key.
        checked = await _check(tc, proposal, typed)
        pinned = to_jsonable_python(checked.pinned)
        proposal = await decidable(session, proposal_id, caller=caller, now=now)
        if proposal.args != started:
            raise Conflict(
                f"Proposal P{proposal_id} changed while this edit was checked. Open Edit again."
            )
        if _differs(proposal.args, pinned):
            raise Moved(_MOVED)
    except Exception:
        await session.rollback()
        raise
    earlier = (proposal.preview.get("edited") or {}).get("fields", [])
    edited: JsonDict = {
        "by": caller,
        "at": now.isoformat(),
        "fields": sorted(set(earlier) | set(values)),
    }
    proposal.args = to_jsonable_python(typed | pinned)
    proposal.preview = checked.preview | {"edited": edited}
    await redraw(session, proposal)
    await session.commit()
    return proposal
