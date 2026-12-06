"""A tracker registered for one block of a test, and gone after it."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from orchestrator.adapters.registry import (
    TrackerEntry,
    register_tracker,
    registered_trackers,
    unregister,
)
from orchestrator.adapters.webhooks import TrackerWake


@contextmanager
def registered(entry: TrackerEntry) -> Iterator[None]:
    """`entry` registered until the block exits."""
    # The shipped hosts register on the first lookup, so a clash with one raises here and not
    # later inside their import.
    registered_trackers()
    register_tracker(entry)
    try:
        yield
    finally:
        unregister(entry.kind)


class SilentWebhook:
    """The webhook of an entry whose deliveries a test never sends: it verifies none."""

    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        return False

    def read(self, headers: Mapping[str, str], body: bytes) -> TrackerWake:
        return TrackerWake(key=None, may_admit=False, facts={})
