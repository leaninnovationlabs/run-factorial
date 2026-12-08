from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import (
    BaseModel,
    Field,
    PositiveInt,
    model_validator,
)

from orchestrator.api.schemas.common import HealthResponse, _Out
from orchestrator.assistant.config import AssistantSettings

__all__ = [
    "AssistantBackendOut",
    "AssistantCredentialIn",
    "AssistantCredentialOut",
    "AssistantHealthOut",
    "AssistantReadyOut",
    "AssistantSettingsOut",
    "AssistantStoredCredentialOut",
    "ChatConversationIn",
    "ChatConversationOut",
    "ChatConversationPatch",
    "ChatItemOut",
    "ChatItemsOut",
    "ChatMessageAccepted",
    "ChatMessageIn",
    "ChatTurnOut",
    "GitHubTokenOut",
    "ReadyResponse",
    "TurnCredentialIn",
    "TurnCredentialOut",
]


# ---------------------------------------------------------------------- assistant settings


class AssistantCredentialOut(_Out):
    """Whether a credential is stored, never the credential."""

    set: bool
    updated_by: str | None
    updated_at: datetime | None


class AssistantBackendOut(_Out):
    kind: str
    label: str
    #: The sign-ins the page offers: the deployment's offered ones, plus the saved one.
    auth_modes: list[str]
    #: auth mode -> the model the settings page switches to with it.
    default_models: dict[str, str]


class AssistantStoredCredentialOut(_Out):
    """One stored credential's place and provenance, never the credential."""

    backend: str
    auth_mode: str
    updated_by: str
    updated_at: datetime


class AssistantSettingsOut(_Out):
    settings: AssistantSettings
    #: Every stored credential, the saved backend and auth mode's among them, so one left behind
    #: by a switch can be seen and removed.
    credentials: list[AssistantStoredCredentialOut]
    backends: list[AssistantBackendOut]
    #: `<backend>:<auth_mode>` entries the deployment offers (`FACTORIAL_ASSISTANT__OFFERED`); the
    #: saved one may be missing, and the page then marks it no longer offered.
    offered: list[str]
    #: Same gate as sending a message: enabled, and a stored credential or a Bedrock mint.
    ready_to_send: bool
    #: The `assistant_status` row as the organization's saved backend sees it
    #: (`assistant_settings.backend_status`), written by the assistant process at start; null
    #: before then.
    status: dict[str, Any] | None


class AssistantReadyOut(_Out):
    """What the chat needs to say the assistant is not set up, for a caller who cannot read the
    settings themselves. `credential_updated_at` changes when the credential does, so a chat
    holding a refusal sees the fix even when the other fields read the same."""

    enabled: bool
    credential_set: bool
    credential_updated_at: datetime | None
    ready_to_send: bool
    #: The sentence a send would be refused with (`assistant_not_ready`), null when it would go.
    refusal: str | None
    #: Whether the saved backend takes an image attached to a message; a text file always goes.
    accepts_images: bool


class AssistantCredentialIn(BaseModel):
    #: A Codex `auth.json` holds two JWTs and a refresh token, about 4 KB and more for some
    #: accounts.
    value: str = Field(min_length=1, max_length=16384)


# ---------------------------------------------------------------------------- assistant chat


class ChatConversationIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class ChatConversationPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None


class ChatConversationOut(_Out):
    id: int
    title: str | None
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class ChatItemOut(_Out):
    """One thing the Drawer draws. `rev` moves on every write, so the latest payload of an item
    is the one with the highest `rev`; it is also the stream's event id."""

    id: int
    turn_id: int | None
    kind: str
    payload: dict[str, Any]
    final: bool
    rev: int
    created_at: datetime


class ChatTurnOut(_Out):
    id: int
    status: str
    stop_reason: str | None
    failure_reason: str | None
    failure_message: str | None
    cost_usd: Decimal | None
    cost_source: str | None


class ChatItemsOut(_Out):
    items: list[ChatItemOut]
    #: The conversation's live turn, or else its last one.
    turn: ChatTurnOut | None


class GitHubTokenOut(_Out):
    """How the assistant process reads `repos` (design.md §7.18): a read-only token minted for
    one App and owner, or, for a token project, no token and the API's read proxy as
    `base_url`. An entry of the deployment's own App names its bot login, whose setting the
    process is not given. A GitLab project's entry is always that proxy, and names the project
    and the bot login its tools read, which the process has no other way to learn."""

    repos: list[str]
    token: str
    expires_at: datetime
    base_url: str
    forge: Literal["github", "gitlab"] = "github"
    project_id: int | None = None
    bot_login: str = ""


class TurnCredentialIn(BaseModel):
    """The backend and auth mode the assistant's turn will run."""

    backend: str
    auth_mode: str


class TurnCredentialOut(BaseModel):
    credential: str


class ChatPointedIn(BaseModel):
    """Something on the dashboard the person pointed at, as their browser read it off the page.
    All of it is kept on the item; `assistant/prompt.py` decides what the model is told."""

    #: The chip's words.
    label: str = Field(min_length=1, max_length=80)
    #: What was there to read.
    text: str = Field(default="", max_length=2000)
    page: str | None = Field(default=None, max_length=512)
    #: The nearest dashboard link: a row's ticket, say.
    href: str | None = Field(default=None, max_length=512)
    #: The control's `data-assist-anchor`, where it carries one.
    anchor: str | None = Field(default=None, max_length=64)
    #: In the config editor: the file, and the first and last line pointed at.
    file: str | None = Field(default=None, max_length=256)
    lines: tuple[PositiveInt, PositiveInt] | None = None


class ChatAttachmentIn(BaseModel):
    """A file attached to a message, in the request itself: `data` is its bytes in base64, which
    for the largest image the assistant takes, 3.75 MB, is five million characters. What the file
    is, and whether it is too large, `assistant/attachments.py` decides from the bytes."""

    name: str = Field(min_length=1, max_length=120)
    data: str = Field(min_length=1, max_length=5_400_000)


class ChatMessageIn(BaseModel):
    text: str = Field(default="", max_length=8000)
    #: The dashboard route the message was sent from. A path that is not a dashboard page is
    #: kept on the item but never reaches the model.
    page: str | None = Field(default=None, max_length=512)
    context: list[ChatPointedIn] = Field(default_factory=list, max_length=5)
    attachments: list[ChatAttachmentIn] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _says_something(self) -> ChatMessageIn:
        if not self.text.strip() and not self.context and not self.attachments:
            raise ValueError("a message needs words, something pointed at or a file")
        return self


class ProposalEditIn(BaseModel):
    """The owner's new text for a pending proposal, by `GET …/editable`'s keys. Each value's
    limits are its tool's own (`mcp_server/chat/edits.py`)."""

    values: dict[str, str | None]


class ChatMessageAccepted(_Out):
    turn_id: int


class AssistantHealthOut(_Out):
    ok: bool
    message: str | None
    #: When the assistant process last ran its check: an old one may be a process long gone.
    at: datetime | None


class ReadyResponse(HealthResponse):
    #: The assistant process's preflight, as it last started; null when it never has.
    assistant: AssistantHealthOut | None
