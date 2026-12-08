"""One HTTP client per set of connection settings, shared across ticks, for the GitLab forge and
the Jira tracker."""

from __future__ import annotations

import asyncio
import hashlib
import weakref
from collections.abc import Callable
from typing import Protocol

__all__ = ["ClientPool", "fingerprint", "for_loop"]


class _Closable(Protocol):
    async def aclose(self) -> None: ...


class ClientPool[S, C: _Closable]:
    """One client per set of settings, as `github.pool` keeps one per connection.

    A client per call built an `httpx.AsyncClient`, and with a CA an `SSLContext`, for every
    ticket on every tick and every API read, and none was ever closed: sockets and memory grew
    in the long-running worker, and each request paid a fresh TLS handshake. A changed token,
    host or CA is a new fingerprint and a new client; the old one is closed once no project
    resolves to it, after the requests it has in flight (the client's `aclose`).
    """

    def __init__(self, make: Callable[[S], C], fingerprint: Callable[[S], str]) -> None:
        self._make = make
        self._fingerprint = fingerprint
        self._clients: dict[str, C] = {}
        self._fingerprints: dict[int, str] = {}

    async def client(self, project_id: int, settings: S) -> C:
        fingerprint = self._fingerprint(settings)
        if self._fingerprints.get(project_id) != fingerprint:
            await self.forget(project_id)
            self._fingerprints[project_id] = fingerprint
        client = self._clients.get(fingerprint)
        if client is None:
            client = self._clients[fingerprint] = self._make(settings)
        return client

    async def forget(self, project_id: int) -> None:
        old = self._fingerprints.pop(project_id, None)
        if old is not None and old not in self._fingerprints.values():
            replaced = self._clients.pop(old, None)
            if replaced is not None:
                await replaced.aclose()


def fingerprint(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def for_loop[P](
    pools: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, P], make: Callable[[], P]
) -> P:
    """The running loop's pool, made on first use. Per event loop, because an
    `httpx.AsyncClient`'s pooled connections belong to the loop that opened them."""
    loop = asyncio.get_running_loop()
    found = pools.get(loop)
    if found is None:
        found = pools[loop] = make()
    return found
