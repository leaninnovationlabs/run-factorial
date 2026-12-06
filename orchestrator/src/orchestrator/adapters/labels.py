"""The factorial status labels: the one vocabulary every tracker carries.

A ticket's step and status (blocked, interrupted, waiting, exit, done) are written back to the
tracker as labels, and the loop reads them back as gestures. Nothing here is specific to one
tracker, so the worker imports this module rather than a tracker package. Each tracker states
which names it can hold as a `LabelRule`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

#: What the projector WRITES. One prefix, because an issue must carry one vocabulary, not two.
LABEL_PREFIX: Final = "factorial:"
#: What the projector RECOGNISES as its own. Both names, permanently while any repo or open
#: issue still carries the old one (issue #138). Two different things depend on this:
#: `desired_status_labels`'s sweep decides which labels are the orchestrator's to REMOVE — a
#: prefix missing here reads as a human's label and is kept for ever — and the `*_LABELS` sets
#: below decide which labels the loop READS as a gesture.
LABEL_PREFIXES: Final = ("adlc:", "factorial:")


def _vocabularies(suffix: str) -> frozenset[str]:
    """Every spelling of one status label. The loop recognises all of them and writes one.

    A parked ticket is recognised by its label being PRESENT, and REMOVAL is the release
    gesture. So a set that knows only the current vocabulary reads an issue still carrying the
    old spelling as already released, and acts on it — which on a rename is every parked ticket
    in the fleet, on the same tick.
    """
    return frozenset(f"{prefix}{suffix}" for prefix in LABEL_PREFIXES)


LABEL_BLOCKED: Final = f"{LABEL_PREFIX}blocked"
BLOCKED_LABELS: Final = _vocabularies("blocked")

#: A run a human stopped from the dashboard (decision 26). Parks the ticket exactly as
#: `LABEL_BLOCKED` does — removing it is the release — but says a different thing happened,
#: and releases into a resume rather than a fresh attempt.
LABEL_INTERRUPTED: Final = f"{LABEL_PREFIX}interrupted"
INTERRUPTED_LABELS: Final = _vocabularies("interrupted")

#: A run idle-parked waiting on a human (decisions 26, 56). Parks and releases like
#: `LABEL_INTERRUPTED`, and like it sits beside the step label.
LABEL_WAITING: Final = f"{LABEL_PREFIX}waiting"
WAITING_LABELS: Final = _vocabularies("waiting")

#: A ticket taken off the factory floor (decision 29). Parks like the three above — removing it
#: is the release — but with its own status, `exited`, so a reader can tell "sent away" from
#: "escalated" without reading the issue. NOT in `PARKING_LABELS`: that set answers "is a
#: BLOCKED ticket still waiting", and an exited ticket is not blocked.
LABEL_EXIT: Final = f"{LABEL_PREFIX}exit"
EXIT_LABELS: Final = _vocabularies("exit")

#: Labels whose presence means a BLOCKED ticket is still waiting on a human. A parked ticket
#: is recognised by a label being PRESENT, so a parking label missing from this set makes the
#: loop read the ticket as already released and act on it immediately.
PARKING_LABELS: Final = BLOCKED_LABELS | INTERRUPTED_LABELS | WAITING_LABELS
LABEL_DONE: Final = f"{LABEL_PREFIX}done"
DONE_LABELS: Final = _vocabularies("done")

#: Reserved suffixes. A step named `blocked` or `done` would collide with the status labels, so
#: config validation should reject those names rather than this module disambiguating at runtime.
_RESERVED: Final = BLOCKED_LABELS | DONE_LABELS | EXIT_LABELS


@dataclass(frozen=True, slots=True)
class LabelRule:
    """Which label names a tracker can hold. A step or process name is the operator's, so the
    label made from it can exceed what the tracker accepts."""

    max_chars: int
    #: Characters a label may not contain.
    forbidden: frozenset[str] = frozenset()
    #: The tracker defines a label the first time a ticket carries it, so none is defined
    #: beforehand and nothing asks for a definition.
    defined_on_use: bool = False

    def refuses(self, label: str) -> str | None:
        """Why the tracker cannot hold `label`, or None when it can."""
        found = next((char for char in label if char in self.forbidden), None)
        if found is not None:
            return f"contains {found!r}"
        if len(label) > self.max_chars:
            return f"longer than {self.max_chars} characters"
        return None


def step_label(step: str) -> str:
    label = f"{LABEL_PREFIX}{step}"
    if label in _RESERVED:
        raise ValueError(f"step name {step!r} collides with the reserved status label {label!r}")
    return label


def step_from_label(label: str) -> str | None:
    """The step name inside a config's `ticketLabel`, or None if it names no step at all.

    The inverse of `step_label`, and it accepts either vocabulary: a pinned config still says
    `adlc:<step>` while a freshly synced one says `factorial:<step>`, and both mean the same
    step. Which prefix the issue then CARRIES is `step_label`'s decision, not this one's.
    """
    for prefix in LABEL_PREFIXES:
        if label.startswith(prefix):
            return label.removeprefix(prefix)
    return None


def desired_status_labels(
    current: Iterable[str],
    *,
    step: str | None = None,
    blocked: bool = False,
    interrupted: bool = False,
    waiting: bool = False,
    exited: bool = False,
    done: bool = False,
) -> frozenset[str]:
    """The full label set to `PUT` on the issue.

    Rules: exactly one `factorial:<step>` label when a step is given, plus `factorial:blocked` /
    `factorial:interrupted` / `factorial:waiting` / `factorial:exit` / `factorial:done` when those
    hold; every label this module recognises as its own is dropped, and every non-`factorial:`
    label is preserved untouched — humans own those, and observing a human's label is not a
    licence to delete it (design.md §2 decision 2).

    Returned as a set, not a diff, because GitHub's set-labels call is a replacement: computing
    the whole desired set here is what makes the projection idempotent.
    """
    kept = {label for label in current if not label.startswith(LABEL_PREFIXES)}
    if step is not None:
        kept.add(step_label(step))
    if blocked:
        kept.add(LABEL_BLOCKED)
    if interrupted:
        # A STATUS label beside the step label, exactly like `blocked` — not a step label itself.
        # Without this flag the caller's only route is the generic `factorial:`-prefix branch, which
        # reads "interrupted" as a step NAME and writes `factorial:interrupted` INSTEAD of
        # `factorial:build`, losing the one thing a reader wants from a parked ticket: where it
        # stopped.
        kept.add(LABEL_INTERRUPTED)
    if waiting:
        kept.add(LABEL_WAITING)
    if exited:
        kept.add(LABEL_EXIT)
    if done:
        kept.add(LABEL_DONE)
    return frozenset(kept)
