"""Interruptible sleeps for the long-running loops."""

from __future__ import annotations

import asyncio
import contextlib

__all__ = ["pause", "wait_either"]


async def pause(stopping: asyncio.Event, seconds: float) -> None:
    """Sleep `seconds`, or less if told to stop."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stopping.wait(), timeout=seconds)


async def wait_either(first: asyncio.Event, stopping: asyncio.Event, seconds: float | None) -> None:
    """Sleep until `first` or `stopping` is set, or `seconds` (if any) elapse."""
    waiters = [asyncio.create_task(first.wait()), asyncio.create_task(stopping.wait())]
    try:
        await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
