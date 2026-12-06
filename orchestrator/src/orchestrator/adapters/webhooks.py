"""A tracker's own webhook, for a tracker that is not a code host.

A delivery is a wake and nothing more (design.md §2.1): it names the ticket it is about so the
worker polls that ticket now, and the poll, never the delivery, says what changed. The tracker's
registration (`TrackerEntry.webhook`) verifies a delivery against its webhook credential
(`TrackerEntry.webhook_credential`, one of the credentials its connection stores) before anything
else of it is read, as the GitHub routes do: the receiver needs no port, so no other credential
of the tracker is decrypted for a delivery.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

__all__ = ["TrackerWake", "TrackerWebhook"]


@dataclass(frozen=True, slots=True)
class TrackerWake:
    """What a verified delivery is about."""

    #: The ticket the delivery names, as the tracker's grammar writes its key; None for none.
    key: str | None
    #: Whether its action can make that ticket admissible, as a new or relabelled one.
    may_admit: bool
    #: For the audit row: the delivery's metadata, never a title, a body or a comment's text.
    #: The event log refuses a credential-shaped name (`key`, `issue_key`, `token`, …).
    facts: Mapping[str, object]


class TrackerWebhook(Protocol):
    """`headers` find a name in any case, as HTTP's do. `verify` is a constant-time compare and
    never raises; the receiver reads one that does as a failed verification. `read` takes only a
    body `verify` accepted, and never raises: a body it cannot read names no ticket."""

    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool: ...

    def read(self, headers: Mapping[str, str], body: bytes) -> TrackerWake: ...
