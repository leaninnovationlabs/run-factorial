from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    field_validator,
)

from orchestrator.api.schemas.common import _Out

__all__ = [
    "McpMinterOut",
    "McpTokenIndex",
    "McpTokenMintIn",
    "McpTokenMinted",
    "McpTokenOut",
    "McpTokenState",
    "McpToolCatalog",
    "McpToolOut",
]


# --------------------------------------------------------------------------- mcp tokens


McpTokenState = Literal["active", "expired", "revoked", "rotated"]


class McpMinterOut(_Out):
    """Who the dashboard would mint as. A session wins over a bearer sent beside it."""

    email: str | None
    via: Literal["session", "api_token"]
    #: The session's sign-in is over 24 hours old: minting refuses it until the person signs in
    #: again.
    reauth_required: bool


class McpTokenOut(_Out):
    """One minted MCP token, never its jti: that is shown once, inside the token."""

    id: int
    label: str
    access: Literal["read", "write"]
    created_by: str
    minted_via: Literal["session", "api_token"]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    revoked_by: str | None = None
    last_used_at: datetime | None = None
    last_used_client: str | None = None
    last_used_ip: str | None = None
    #: `rotated`: signed under an API token since replaced, so it verifies nowhere.
    state: McpTokenState


class McpTokenIndex(_Out):
    minter: McpMinterOut
    mcp_url: str
    #: Every token anyone minted, newest first. There are no roles (decision 12), so anyone signed
    #: in may revoke any of them.
    tokens: list[McpTokenOut]


class McpTokenMintIn(BaseModel):
    """Names no owner: the row records the session's email, or `api-token` for the shared
    bearer, which names no one."""

    label: str = Field(min_length=1, max_length=80)
    access: Literal["read", "write"]

    @field_validator("label")
    @classmethod
    def _printable_label(cls, value: str) -> str:
        # Format characters too: a bidi override or a zero-width space makes the token list
        # show one label and store another.
        if not value.strip() or not value.isprintable():
            raise ValueError("The label must be visible text with no control or format characters.")
        return value


class McpTokenMinted(BaseModel):
    """The token, this once. Nothing keeps it: the row holds only its jti's sha256."""

    token: str
    row: McpTokenOut


# ------------------------------------------------------------------------------ mcp tools


class McpToolOut(_Out):
    name: str
    title: str | None
    description: str
    #: A read-only token sees only the `factorial:read` tools.
    scope: Literal["factorial:read", "factorial:write"]
    destructive: bool


class McpToolCatalog(_Out):
    """Every tool the MCP server offers, whatever token asks: the dashboard lists them before
    anyone holds a token."""

    tools: list[McpToolOut]
