"""A ticket's live activity, held in process memory so a page polling it, or paging back through
it, does not read the tracker on every request. Each ticket's whole history is read once and
every page is cut from that copy. Never written to Postgres and never logged: the text is the
tracker's (design.md §2.9)."""

from __future__ import annotations

import sys
import time
from collections.abc import Awaitable, Callable
from typing import Final

from orchestrator.adapters.bindings import ActivityItem, ActivityPage, activity_page
from orchestrator.lru import BoundedLRU

__all__ = ["PAGE_SIZE", "TTL_SECONDS", "WHOLE", "cached_activity"]

#: Above the dashboard's 60-second poll, so each poll of a page left open reads the tracker at
#: most every other time.
TTL_SECONDS: Final = 90.0
PAGE_SIZE: Final = 100
#: The read that fills the copy: no tracker holds this many items.
WHOLE: Final = sys.maxsize

_held: BoundedLRU[int, tuple[float, tuple[ActivityItem, ...]] | None] = BoundedLRU(256)


async def cached_activity(
    ticket_id: int, before: str | None, read: Callable[[], Awaitable[ActivityPage]]
) -> ActivityPage:
    """The page before the item `before` names, cut from the ticket's history that `read` gave
    under `TTL_SECONDS` ago, or reads it again. `read` must return the whole history."""
    now = time.monotonic()
    held = _held.get(ticket_id, None)
    if held is not None and held[0] <= now:
        _held.pop(ticket_id, None)
        held = None
    if held is None:
        held = (now + TTL_SECONDS, (await read()).items)
        _held.put(ticket_id, held)
    return activity_page(held[1], before=before, limit=PAGE_SIZE)
