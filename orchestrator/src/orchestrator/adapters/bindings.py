"""Per-project tracker and forge ports, and the binding that pairs one of each.

The worker talks to `ProjectBindings`: the pair, with the reference each side is addressed by.
Registries construct the ports; GitHub's App client and GitLab's per-project client stay behind
the factories (tech-stack.md decision 90).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import SecretStr

from orchestrator.actions import ContractGitHub
from orchestrator.adapters.display import HostDisplay
from orchestrator.adapters.keys import KeyGrammar
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.people import IDENTITY, People
from orchestrator.adapters.split import CompositeStateSource, Forge, Tracker
from orchestrator.adapters.state import CommentState, IssueState, StateSource
from orchestrator.forge.media import (
    Fetched,
    ItemRef,
    MediaLimits,
    MediaRef,
    MediaTransient,
    Unavailable,
)

__all__ = [
    "ActivityItem",
    "ActivityPage",
    "Bindings",
    "CodeWrites",
    "ForgePort",
    "IssueActivityReader",
    "MarkerUnconfirmed",
    "MediaFactory",
    "ProjectBindings",
    "RoutedMedia",
    "TicketWrites",
    "TrackerCheck",
    "TrackerPerson",
    "TrackerPort",
    "activity_page",
    "last_line",
    "marker_line",
]


class MarkerUnconfirmed(Exception):
    """A tracker's marker search hit its page cap before any marked ticket, so whether one
    exists is unknown."""


def marker_line(marker: str) -> str:
    """The HTML comment that carries `marker` as a ticket body's last line: hidden on the
    rendered ticket, and exact to compare."""
    return f"<!-- {marker} -->"


def last_line(body: str) -> str | None:
    """A ticket body's last line, which is where `marker_line` goes."""
    lines = body.rstrip().splitlines()
    return lines[-1] if lines else None


class TicketWrites(Protocol):
    """What the worker writes on a ticket, at the tracker's reference."""

    async def set_labels(self, key: str, labels: Iterable[str]) -> None: ...
    async def set_assignees(self, key: str, users: Iterable[str]) -> None: ...
    async def comment(self, key: str, body: str) -> None: ...
    async def close(self, key: str) -> None: ...


class CodeWrites(Protocol):
    """What the worker writes on a pull request, at the code repository."""

    async def comment_pr(self, number: int, body: str) -> None: ...
    async def merge_pr(
        self,
        number: int,
        *,
        merge_method: Literal["merge", "squash", "rebase"] = "squash",
        commit_title: str | None = None,
        sha: str | None = None,
    ) -> str: ...


MediaFactory = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class RoutedMedia:
    """The images of a project whose tickets live elsewhere than its code: an item of the ticket
    is fetched by the tracker's source, one of a pull request by the code host's. A side with no
    source leaves its items unfetched (`None`).

    The limits are the run's, not each side's: each source enforces them over its own items, so
    the count, the bytes and the time are counted again across both here."""

    ticket: Any | None
    code: Any | None
    limits: MediaLimits = field(default_factory=MediaLimits)

    async def resolve(
        self, wanted: Sequence[tuple[ItemRef, MediaRef]]
    ) -> tuple[Fetched | Unavailable | None, ...]:
        out: list[Fetched | Unavailable | None] = [None] * len(wanted)
        try:
            async with asyncio.timeout(self.limits.budget_seconds):
                for source, on_ticket in ((self.ticket, True), (self.code, False)):
                    at = [i for i, (item, _) in enumerate(wanted) if item.on_ticket is on_ticket]
                    if source is None or not at:
                        continue
                    outcomes = await source.resolve([wanted[i] for i in at])
                    for i, outcome in zip(at, outcomes, strict=True):
                        out[i] = outcome
        except TimeoutError:
            raise MediaTransient(
                f"resolving images took over {self.limits.budget_seconds:g} s"
            ) from None
        count = total = 0
        for i, outcome in enumerate(out):
            if not isinstance(outcome, Fetched):
                continue
            if count >= self.limits.images:
                out[i] = Unavailable(outcome.ref, f"over the {self.limits.images}-image limit")
            elif total + len(outcome.content) > self.limits.run_bytes:
                out[i] = Unavailable(
                    outcome.ref, f"over the {self.limits.run_bytes // (1024 * 1024)} MB run limit"
                )
            else:
                count += 1
                total += len(outcome.content)
        return tuple(out)


@dataclass(frozen=True, slots=True)
class TrackerCheck:
    """A tracker's verdict on its own connection, as a readiness row shows it."""

    state: Literal["ok", "warn", "blocked", "unknown"]
    summary: str
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class TrackerPerson:
    """Someone a tracker can assign: `id` is what `tracker_users` stores, `name` what a person
    reads."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class ActivityItem:
    """One entry of a ticket's conversation, read live and never stored. `event` is one of
    `labeled`, `unlabeled`, `assigned`, `unassigned`, `review_requested`, `closed`, `reopened`,
    `renamed`; `detail` is the assignee, the requested reviewer, or the new title."""

    kind: Literal["comment", "event"]
    id: str
    at: str
    actor: str | None
    is_bot: bool
    body: str | None = None
    event: str | None = None
    labels: tuple[str, ...] = ()
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class ActivityPage:
    """Oldest first. `older` is the cursor that reads the items before these, None when there
    are none."""

    items: tuple[ActivityItem, ...]
    older: str | None


@runtime_checkable
class IssueActivityReader(Protocol):
    """A tracker that can read a ticket's comments and history: not every one can."""

    async def issue_activity(
        self, ref: str, key: str, *, before: str | None = None, limit: int = 100
    ) -> ActivityPage: ...


def activity_page(
    items: Iterable[ActivityItem], *, before: str | None, limit: int
) -> ActivityPage:
    """The newest `limit` of `items` older than the item `before` names, oldest first. The
    cursor is the oldest item's id; one that names no item reads as nothing older."""
    ordered = sorted(items, key=lambda item: _instant(item.at))
    if before is not None:
        at = next((i for i, item in enumerate(ordered) if item.id == before), 0)
        ordered = ordered[:at]
    page = ordered[-limit:] if limit > 0 else []
    older = page[0].id if page and len(ordered) > len(page) else None
    return ActivityPage(tuple(page), older)


def _instant(at: str) -> datetime:
    """Two endpoints of one tracker may spell a time differently (`.000Z`, `+00:00`)."""
    try:
        return datetime.fromisoformat(at)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


class TrackerPort(Protocol):
    """One project's ticket host. Factory: `(session, project) -> TrackerPort | None`."""

    @property
    def kind(self) -> str: ...
    @property
    def bot_login(self) -> str: ...
    @property
    def keys(self) -> KeyGrammar: ...
    @property
    def closes_on_merge(self) -> bool:
        """Whether merging a pull request that names a ticket closes it, as a host's own issues
        do. Factorial relies on it only for a ticket in the code repository
        (`ProjectBindings.ticket_in_code_repo`)."""
        ...

    @property
    def label_rule(self) -> LabelRule:
        """Which labels its tickets can carry: its registration's `labels`."""
        ...

    @property
    def max_assignees(self) -> int | None:
        """How many assignees a ticket can hold, None for no limit: its registration's
        `max_assignees`. A projection gives the first that many of a step's users."""
        ...

    @property
    def withheld_secrets(self) -> frozenset[str]:
        """The stored secrets no run receives: its registration's `credentials`. Factorial
        acts on the tracker for a run, so a run never holds them (design.md §7.1 item 9)."""
        ...

    async def check(self, ref: str) -> TrackerCheck:
        """Whether the connection serves `ref`, for the project's readiness. A tracker that is
        the code host answers `ok`: the access rows already cover its connection.

        Bounded: it returns or raises within the client's own timeout, and the readiness route
        stops waiting anyway. Its words reach the page as given, so neither they nor an
        exception's message may carry the credential."""
        ...

    def observe(self, ref: str, key: str) -> Tracker: ...
    def writes(self, ref: str) -> TicketWrites: ...
    async def ticket(self, ref: str, key: str) -> IssueState | None:
        """The ticket as its tracker has it now; None when the tracker has no such ticket."""
        ...

    async def ticket_comments(self, ref: str, key: str) -> Sequence[CommentState]: ...
    def ticket_href(self, ref: str, key: str) -> str:
        """The ticket's page: what the registration's `display` gives for `ref`."""
        ...

    async def candidates(self, ref: str) -> Sequence[IssueState]: ...
    async def listed_ticket(
        self, ref: str, key: str, labels: Sequence[str], listings: Any | None
    ) -> IssueState | None: ...
    def hold_until(self, ref: str) -> datetime | None: ...
    def media(self, ref: str) -> MediaFactory | None: ...
    def media_refs(self, text: str) -> Sequence[Any]: ...
    def is_delivery_author(self, login: str) -> bool: ...
    def inert_comment(self, body: str) -> str:
        """`body` as the tracker will show it, with nothing in it the tracker would act on. A
        comment posted for a run is written as Factorial's account, so a command in it, such as
        GitLab's quick actions, would run as Factorial."""
        ...

    async def labels(self, ref: str) -> frozenset[str]:
        """The label names defined at `ref`: the palette, not one ticket's. Bounded, and an
        exception's message never carries the credential, as for `check`."""
        ...

    async def create_label(self, ref: str, name: str, colour: str, description: str) -> None:
        """Define one label at `ref`. A label that exists already is left as it is."""
        ...

    async def assignable(self, ref: str, user: str) -> bool: ...
    async def find_people(self, ref: str, query: str) -> Sequence[TrackerPerson]:
        """At most 20 people assignable at `ref` whose name matches `query`. A code host answers
        none: its people are its logins, which a person types."""
        ...

    async def name_people(self, ref: str, ids: Sequence[str]) -> Mapping[str, str]:
        """The name of each of `ids` the tracker knows; an id it does not know is absent."""
        ...

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState: ...
    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        """The earliest ticket at `ref` that `creator` touched since `since` whose body ends with
        `marker_line(marker)`, or None. Raises `MarkerUnconfirmed` when the search could not read
        far enough to say."""
        ...


class ForgePort(Protocol):
    """One project's code host. Factory: `(session, project) -> ForgePort | None`.

    It reads branches, pull requests and checks, and never a ticket: the key is the tracker's.
    """

    @property
    def kind(self) -> str: ...
    @property
    def bot_login(self) -> str: ...
    @property
    def withheld_secrets(self) -> frozenset[str]: ...
    @property
    def display(self) -> HostDisplay: ...

    def observe(self, repo: str) -> Forge: ...
    def writes(self, repo: str) -> CodeWrites: ...
    def contract(self, repo: str) -> ContractGitHub: ...
    def media(self, repo: str) -> MediaFactory | None: ...
    def media_refs(self, text: str) -> Sequence[Any]: ...
    def is_delivery_author(self, login: str) -> bool: ...
    def hold_until(self, repo: str) -> datetime | None: ...
    async def trees(self, repo: str, sha: str) -> Sequence[Any]: ...
    async def compare(self, repo: str, base: str, head: str) -> Any: ...
    async def sweep_run_credentials(
        self, repo: str, *, active_run_ids: frozenset[int]
    ) -> int: ...
    async def grant_run_secrets(
        self,
        repo: str,
        run_id: int,
        *,
        now: datetime,
        permissions: Mapping[str, str],
    ) -> Mapping[str, SecretStr]: ...
    async def release_run_credential(self, repo: str, run_id: int) -> None: ...


@dataclass(frozen=True, slots=True)
class Bindings:
    """The tracker and forge one project uses this tick."""

    tracker: TrackerPort
    forge: ForgePort


@dataclass(frozen=True, slots=True)
class ProjectBindings:
    """A project's `Bindings`, each side addressed by its own reference: the tracker by the
    ticket source's (`db.models.intake_repo`), the forge by the project's repository. `people`
    names the tracker's user for each code-host login a process file gives."""

    bindings: Bindings
    code_repo: str
    tracker_ref: str
    people: People = IDENTITY

    @property
    def tracker(self) -> TrackerPort:
        return self.bindings.tracker

    @property
    def forge(self) -> ForgePort:
        return self.bindings.forge

    @property
    def ticket_in_code_repo(self) -> bool:
        """Whether the ticket is an issue of the code repository, as a pull request there can
        close it. A tracker of another kind never keeps its tickets there."""
        return (
            self.tracker.kind == self.forge.kind
            and self.tracker_ref.lower() == self.code_repo.lower()
        )

    def snapshot(self, key: str) -> StateSource:
        """One `StateSource` for the predicate library: the ticket read by the tracker, the code
        by the forge. The two sources' reads never overlap, so a project whose tracker and forge
        are one host pays what a single source paid."""
        return CompositeStateSource(
            self.tracker.observe(self.tracker_ref, key), self.forge.observe(self.code_repo)
        )

    def ticket_writes(self) -> TicketWrites:
        return self.tracker.writes(self.tracker_ref)

    def code_writes(self) -> CodeWrites:
        return self.forge.writes(self.code_repo)

    def media(self) -> MediaFactory | None:
        """Where a ticket lives in the code repository, one source serves both sides, as it
        always did. Elsewhere an image is fetched from the repository its text is in."""
        tracker_media = self.tracker.media(self.tracker_ref)
        forge_media = self.forge.media(self.code_repo)
        if self.ticket_in_code_repo:
            return tracker_media or forge_media
        if tracker_media is None and forge_media is None:
            return None

        def routed(_repo: str) -> RoutedMedia:
            return RoutedMedia(
                tracker_media(self.tracker_ref) if tracker_media else None,
                forge_media(self.code_repo) if forge_media else None,
            )

        return routed

    def media_refs(self, text: str) -> Sequence[Any]:
        """The links of both sides' grammars, once each by asset: the text may be a ticket's or
        a pull request's, and a link only one grammar knows is still that side's."""
        refs = self.tracker.media_refs(text)
        if self.tracker.kind == self.forge.kind:
            return refs
        merged: dict[str, Any] = {}
        for ref in (*refs, *self.forge.media_refs(text)):
            merged.setdefault(ref.asset, ref)
        return tuple(merged.values())
