"""An HTTP client that closes after the requests it has in flight, shared by the GitLab and Jira
clients."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

__all__ = ["DeferredCloseHttp"]


class DeferredCloseHttp:
    _http: httpx.AsyncClient | None
    _in_flight: int
    _closing: bool

    def _init_http(self) -> None:
        self._http = None
        self._in_flight = 0
        self._closing = False

    async def _open(self) -> httpx.AsyncClient:
        raise NotImplementedError

    async def aclose(self) -> None:
        """Close the HTTP client now, or when the last request in flight ends. A caller still
        holding this client afterwards gets a connection for each request, closed as it ends."""
        self._closing = True
        if not self._in_flight:
            await self._close_http()

    async def _close_http(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    @asynccontextmanager
    async def _held(self) -> AsyncIterator[httpx.AsyncClient]:
        """The HTTP client for one request, which `aclose` waits for."""
        http = await self._open()
        self._in_flight += 1
        try:
            yield http
        finally:
            self._in_flight -= 1
            if self._closing and not self._in_flight:
                await self._close_http()
