"""Refusals more than one route module makes, so the rule is stated once. The wake a request
sends, and the wait for its pass, are `api.wakes`. A refusal an MCP tool makes too lives with
its service instead (`api.services.tickets.refuse_while_quarantined`).
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from orchestrator.secrets.store import NAME_RE

__all__ = [
    "MAX_BODY_BYTES",
    "BodyTooLarge",
    "NoEchoRoute",
    "capped_body",
    "read_capped_body",
    "refuse_bad_name",
]

#: No webhook we act on is remotely this big (GitHub's own cap is 25 MB). Enforced before the body
#: is buffered: the signature needs the whole body, so the cap is all an anonymous sender meets.
MAX_BODY_BYTES = 2 * 1024 * 1024


class BodyTooLarge(Exception):
    """A request body passed the cap `capped_body` was given."""


async def capped_body(request: Request, limit: int) -> bytes:
    """The body, refused once it passes the cap: on the declared length before any of it is
    read, and on the bytes read so far when no length is declared."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > limit:
        raise BodyTooLarge
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise BodyTooLarge
    return bytes(body)


async def read_capped_body(request: Request, limit: int = MAX_BODY_BYTES) -> bytes:
    """`capped_body` as a webhook route answers it: 413 past the cap."""
    try:
        return await capped_body(request, limit)
    except BodyTooLarge:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="payload too large"
        ) from None


def refuse_bad_name(name: str, noun: str) -> None:
    """422 for a secret or credential name that could not be an environment variable."""
    if not NAME_RE.match(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"The {noun} name must match [A-Za-z_][A-Za-z0-9_]{{0,63}}.",
        )


class NoEchoRoute(APIRoute):
    """A 422 that names where and why, never the `input`, so a refused secret is not echoed."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [
                    {
                        key: value.removeprefix("Value error, ") if key == "msg" else value
                        for key, value in error.items()
                        if key != "input"
                    }
                    for error in exc.errors()
                ]
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={"detail": jsonable_encoder(errors)},
                )

        return handle
