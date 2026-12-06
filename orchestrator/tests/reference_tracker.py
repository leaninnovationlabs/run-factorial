"""The reference tracker: a tracker that hosts no code, for tests only.

Its tickets are keyed `REF-12`, its users are account ids such as `acc-1` and never code-host
logins, and it verifies its own webhook. It shares nothing with GitHub or GitLab, so a test that
passes with it proves the tracker contract holds for a tracker unlike a code host. Nothing
registers it at import: a test registers it for one block with
`tests.tracker_entries.registered(reference_entry(tracker))`.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import quote

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import (
    MediaFactory,
    TicketWrites,
    TrackerCheck,
    TrackerPerson,
    TrackerPort,
    marker_line,
)
from orchestrator.adapters.connection import ConnectionRefused, SettingField, TrackerSettings
from orchestrator.adapters.display import TrackerDisplay
from orchestrator.adapters.keys import KeyGrammar, PrReference
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.registry import HostFailure, TrackerEntry
from orchestrator.adapters.state import CommentState, IssueState
from orchestrator.adapters.webhooks import TrackerWake
from orchestrator.db.models import Project
from orchestrator.forge.hosts import HostRefused, checked_base_url

__all__ = [
    "REFERENCE_KEYS",
    "REFERENCE_KIND",
    "REFERENCE_SETTINGS",
    "REFERENCE_TOKEN",
    "REFERENCE_WEBHOOK_SECRET",
    "SIGNATURE_HEADER",
    "ReferenceFailure",
    "ReferenceKeys",
    "ReferenceTracker",
    "ReferenceWebhook",
    "normalize_ref",
    "reference_entry",
    "sign",
]

REFERENCE_KIND: Final = "reference"
#: The secrets its connection stores: its API token, and what its webhook deliveries are signed
#: with.
REFERENCE_TOKEN: Final = "REFERENCE_TOKEN"
REFERENCE_WEBHOOK_SECRET: Final = "REFERENCE_WEBHOOK_SECRET"
SIGNATURE_HEADER: Final = "X-Reference-Signature"
_ORIGIN: Final = "https://tracker.example"
#: When a seeded ticket was opened, unless the test says.
_LONG_AGO: Final = datetime(2026, 1, 1, tzinfo=UTC)

_PROJECT: Final = r"[A-Z][A-Z0-9]{1,9}"
_NUMBER: Final = r"[1-9][0-9]{0,11}"
_PROJECT_KEY: Final = re.compile(_PROJECT)
_KEY: Final = re.compile(f"{_PROJECT}-{_NUMBER}")
_BRANCH: Final = re.compile(f"[^/]+/({_PROJECT}-{_NUMBER})(?:-.*)?", re.DOTALL)

#: The registration's and the port's: one source, so the two cannot disagree.
_LABELS: Final = LabelRule(255, frozenset(" "))
_CREDENTIALS: Final = frozenset({REFERENCE_TOKEN, REFERENCE_WEBHOOK_SECRET})

#: A delivery's actions; any other is recorded as none.
_ACTIONS: Final = frozenset({"created", "updated", "commented", "deleted"})
_ADMITTING: Final = frozenset({"created", "updated"})


class ReferenceKeys:
    """`REF-12`: a project key, a dash, and a number with no leading zero. Shown as written, and
    a pull request names it without closing it."""

    def parse(self, text: str) -> str | None:
        return text if _KEY.fullmatch(text) else None

    def in_branch(self, branch: str) -> str | None:
        found = _BRANCH.fullmatch(branch)
        return found.group(1) if found else None

    def in_source(self, key: str, ref: str) -> bool:
        return key.rpartition("-")[0] == ref

    def display(self, key: str) -> str:
        return key

    def pr_reference(self, key: str) -> PrReference:
        return PrReference(f"[{key}]", None)


REFERENCE_KEYS: Final[KeyGrammar] = ReferenceKeys()


def normalize_ref(ref: str) -> str:
    """A ticket source's reference: one project key, two to ten capitals and digits."""
    stripped = ref.strip()
    if not _PROJECT_KEY.fullmatch(stripped):
        raise ValueError(f"{stripped!r} is not a project key such as REF")
    return stripped


def _project(key: str) -> str:
    return key.rpartition("-")[0]


def _number(key: str) -> int:
    return int(key.rpartition("-")[2])


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class ReferenceFailure(Exception):
    """The tracker refused a call, as an HTTP API answers with a status."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status} {reason}")
        self.status = status
        self.reason = reason


@dataclass(eq=False)
class ReferenceTracker:
    """A `TrackerPort` over an in-memory store. A test edits `tickets` and `comments` as a person
    on the tracker would, and reads back what Factorial wrote; `writes_log` lists each write
    as `(write, key)`.

    An assignee who is not one of `users` is dropped, as GitHub drops a login it cannot assign,
    so a code-host login written untranslated never lands. A label its rule refuses is a 400."""

    tickets: dict[str, IssueState] = field(default_factory=dict)
    comments: dict[str, list[CommentState]] = field(default_factory=dict)
    writes_log: list[tuple[str, str]] = field(default_factory=list)
    #: The project keys it holds: the references a ticket source may name.
    projects: set[str] = field(default_factory=lambda: {"REF"})
    #: Account ids: who a ticket can be assigned to.
    users: set[str] = field(default_factory=lambda: {"acc-1", "acc-2"})
    #: Account id -> the name a person reads.
    names: dict[str, str] = field(
        default_factory=lambda: {"acc-1": "Alice Example", "acc-2": "Bob Example"}
    )
    #: The label names defined, whichever tickets carry them.
    palette: set[str] = field(default_factory=set)
    #: Key -> who opened the ticket, and when.
    opened: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    #: False stands for a project whose credential is not stored: the registry builds no port.
    connected: bool = True
    bot_login: str = "ref-bot"
    kind: str = REFERENCE_KIND
    #: How many assignees a ticket holds; None for no limit.
    max_assignees: int | None = None
    _comment_ids: Iterator[int] = field(
        default_factory=lambda: itertools.count(1), init=False, repr=False
    )

    # --- seeding, as a person on the tracker ---------------------------------------------------

    def add(
        self,
        key: str,
        *,
        title: str = "",
        body: str = "",
        labels: Iterable[str] = (),
        assignees: Iterable[str] = (),
        state: str = "open",
        author: str = "acc-1",
        at: datetime = _LONG_AGO,
    ) -> IssueState:
        if REFERENCE_KEYS.parse(key) != key or _project(key) not in self.projects:
            raise ValueError(f"{key!r} is no ticket key of {sorted(self.projects)}")
        users = tuple(assignees)
        unknown = [user for user in users if user not in self.users]
        if unknown:
            raise ValueError(f"{unknown} are not users of this tracker")
        ticket = IssueState(
            key=key, title=title, body=body, state=state, labels=frozenset(labels), assignees=users
        )
        self.tickets[key] = ticket
        self.palette |= ticket.labels
        self.opened[key] = (author, at)
        return ticket

    def add_comment(self, key: str, body: str, *, author: str = "acc-1") -> CommentState:
        comment = CommentState(
            author=author, body=body, created_at=_stamp(_now()), id=next(self._comment_ids)
        )
        self.comments.setdefault(key, []).append(comment)
        return comment

    # --- the port ------------------------------------------------------------------------------

    @property
    def keys(self) -> KeyGrammar:
        return REFERENCE_KEYS

    @property
    def closes_on_merge(self) -> bool:
        return False

    @property
    def label_rule(self) -> LabelRule:
        return _LABELS

    @property
    def withheld_secrets(self) -> frozenset[str]:
        return _CREDENTIALS

    async def check(self, ref: str) -> TrackerCheck:
        if ref in self.projects:
            return TrackerCheck("ok", f"project {ref} is reachable")
        return TrackerCheck("blocked", f"the tracker has no project {ref}")

    def observe(self, ref: str, key: str) -> _ReferenceView:
        self._key_of(ref, key)
        return _ReferenceView(self, ref, key)

    def writes(self, ref: str) -> TicketWrites:
        return _ReferenceWrites(self, ref)

    async def ticket(self, ref: str, key: str) -> IssueState | None:
        """None for another project's key too: the tracker holds that ticket, but not at `ref`."""
        if REFERENCE_KEYS.parse(key) != key:
            raise ValueError(f"{key!r} is not a ticket key of {ref}")
        self._project_at(ref)
        return self.tickets.get(key) if _project(key) == ref else None

    async def ticket_comments(self, ref: str, key: str) -> Sequence[CommentState]:
        return await self.observe(ref, key).issue_comments()

    def ticket_href(self, ref: str, key: str) -> str:
        return _display(ref, None).ticket_href(key)

    async def candidates(self, ref: str) -> Sequence[IssueState]:
        self._project_at(ref)
        return tuple(
            ticket
            for key, ticket in sorted(self.tickets.items(), key=lambda item: _number(item[0]))
            if _project(key) == ref and ticket.state == "open"
        )

    async def listed_ticket(
        self, ref: str, key: str, labels: Sequence[str], listings: Any | None
    ) -> IssueState | None:
        del ref, key, labels, listings
        return None

    def hold_until(self, ref: str) -> datetime | None:
        del ref
        return None

    def media(self, ref: str) -> MediaFactory | None:
        del ref
        return None

    def media_refs(self, text: str) -> Sequence[Any]:
        del text
        return ()

    def is_delivery_author(self, login: str) -> bool:
        return bool(self.bot_login) and login == self.bot_login

    def inert_comment(self, body: str) -> str:
        return body

    async def labels(self, ref: str) -> frozenset[str]:
        self._project_at(ref)
        return frozenset(self.palette)

    async def create_label(self, ref: str, name: str, colour: str, description: str) -> None:
        del colour, description
        self._project_at(ref)
        self._refuse_labels((name,))
        self.palette.add(name)

    async def assignable(self, ref: str, user: str) -> bool:
        self._project_at(ref)
        return user in self.users

    async def find_people(self, ref: str, query: str) -> Sequence[TrackerPerson]:
        self._project_at(ref)
        wanted = query.casefold()
        return [
            TrackerPerson(user, name)
            for user, name in sorted(self.names.items())
            if user in self.users and wanted in name.casefold()
        ][:20]

    async def name_people(self, ref: str, ids: Sequence[str]) -> Mapping[str, str]:
        self._project_at(ref)
        return {user: self.names[user] for user in ids if user in self.names}

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState:
        self._project_at(ref)
        self._refuse_labels(labels)
        held = [_number(key) for key in self.tickets if _project(key) == ref]
        key = f"{ref}-{max(held, default=0) + 1}"
        return self.add(
            key,
            title=title,
            body=body,
            labels=labels,
            assignees=[user for user in assignees if user in self.users],
            author=self.bot_login,
            at=_now(),
        )

    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        self._project_at(ref)
        line = marker_line(marker)
        marked = [
            ticket
            for key, ticket in self.tickets.items()
            if _project(key) == ref
            and (opened := self.opened.get(key)) is not None
            and opened[0] == creator
            and opened[1] >= since
            and _last_line(ticket.body) == line
        ]
        return min(marked, key=lambda ticket: _number(ticket.key), default=None)

    # --- the store -----------------------------------------------------------------------------

    def _key_of(self, ref: str, key: str) -> None:
        """A key `ref` can never hold is the caller's mistake, as a host's adapter refuses a key
        outside its grammar."""
        if REFERENCE_KEYS.parse(key) != key or _project(key) != ref:
            raise ValueError(f"{key!r} is not a ticket key of {ref}")

    def _project_at(self, ref: str) -> None:
        if ref not in self.projects:
            raise ReferenceFailure(404, f"no project {ref}")

    def _held(self, ref: str, key: str) -> IssueState:
        self._key_of(ref, key)
        self._project_at(ref)
        ticket = self.tickets.get(key)
        if ticket is None:
            raise ReferenceFailure(404, f"no ticket {key}")
        return ticket

    def _refuse_labels(self, labels: Iterable[str]) -> None:
        for label in labels:
            why = _LABELS.refuses(label)
            if why is not None:
                raise ReferenceFailure(400, f"label {label!r} {why}")

    def _write(self, write: str, ref: str, key: str, **changes: Any) -> IssueState:
        ticket = replace(self._held(ref, key), **changes)
        self.tickets[key] = ticket
        self.writes_log.append((write, key))
        return ticket


@dataclass(slots=True)
class _ReferenceView:
    """One ticket as one tick read it: kept after the first read, as a host's snapshot is."""

    tracker: ReferenceTracker
    ref: str
    key: str
    _issue: IssueState | None = field(default=None, init=False)
    _comments: tuple[CommentState, ...] | None = field(default=None, init=False)

    async def issue(self) -> IssueState:
        if self._issue is None:
            self._issue = self.tracker._held(self.ref, self.key)
        return self._issue

    async def issue_comments(self) -> Sequence[CommentState]:
        if self._comments is None:
            self.tracker._held(self.ref, self.key)
            self._comments = tuple(self.tracker.comments.get(self.key, ()))
        return self._comments

    def is_delivery_author(self, login: str) -> bool:
        return self.tracker.is_delivery_author(login)


@dataclass(frozen=True, slots=True)
class _ReferenceWrites:
    tracker: ReferenceTracker
    ref: str

    async def set_labels(self, key: str, labels: Iterable[str]) -> None:
        names = frozenset(labels)
        self.tracker._refuse_labels(names)
        self.tracker._write("set_labels", self.ref, key, labels=names)
        self.tracker.palette |= names

    async def set_assignees(self, key: str, users: Iterable[str]) -> None:
        kept = tuple(dict.fromkeys(user for user in users if user in self.tracker.users))
        self.tracker._write("set_assignees", self.ref, key, assignees=kept)

    async def comment(self, key: str, body: str) -> None:
        self.tracker._write("comment", self.ref, key)
        self.tracker.add_comment(key, body, author=self.tracker.bot_login)

    async def close(self, key: str) -> None:
        self.tracker._write("close", self.ref, key, state="closed")


def _last_line(body: str) -> str | None:
    lines = body.rstrip().splitlines()
    return lines[-1] if lines else None


def _bytes(text: str) -> bytes:
    # `surrogatepass`: a header is anyone's text, and encoding it must not raise.
    return text.encode("utf-8", "surrogatepass")


def sign(secret: str, body: bytes) -> str:
    """The `X-Reference-Signature` value for `body`."""
    return "sha256=" + hmac.new(_bytes(secret), body, hashlib.sha256).hexdigest()


class ReferenceWebhook:
    """A delivery carries `sign(secret, body)` in `X-Reference-Signature`; its JSON body names
    the ticket under `key` and what happened under `action`."""

    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        given = headers.get(SIGNATURE_HEADER)
        if not isinstance(given, str) or not secret:
            return False
        # Bytes: `compare_digest` raises on a str that is not ASCII.
        return hmac.compare_digest(_bytes(given), _bytes(sign(secret, body)))

    def read(self, headers: Mapping[str, str], body: bytes) -> TrackerWake:
        del headers
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict):
            return TrackerWake(key=None, may_admit=False, facts={})
        key, action = payload.get("key"), payload.get("action")
        known = action if isinstance(action, str) and action in _ACTIONS else None
        return TrackerWake(
            key=key if isinstance(key, str) else None,
            may_admit=known in _ADMITTING,
            facts={"action": known} if known is not None else {},
        )


def _display(ref: str, settings: object) -> TrackerDisplay:
    del settings
    return TrackerDisplay(
        kind=REFERENCE_KIND,
        name="Reference",
        ticket_noun="ticket",
        ticket_url=f"{_ORIGIN}/browse/{{key}}",
        new_ticket_url=f"{_ORIGIN}/projects/{quote(ref, safe='')}/new",
    )


def _failure(exc: BaseException) -> HostFailure | None:
    return HostFailure(exc.status, exc.reason) if isinstance(exc, ReferenceFailure) else None


def _built(tracker: ReferenceTracker) -> TrackerPort:
    return tracker


def _checked_bag(bag: object) -> dict[str, object]:
    if not isinstance(bag, dict) or not isinstance(bag.get("site_url"), str):
        raise ValueError("the reference tracker needs settings.reference.site_url")
    try:
        site = checked_base_url(bag["site_url"])
    except HostRefused as exc:
        raise ValueError(str(exc)) from exc
    if not site.startswith(("http://", "https://")):
        raise ValueError("settings.reference.site_url must be an http or https URL")
    kept: dict[str, object] = {"site_url": site}
    if isinstance(bag.get("account_id"), str):
        kept["account_id"] = bag["account_id"]
    return kept


async def _connected_bag(
    bag: Mapping[str, object], credentials: Mapping[str, SecretStr]
) -> dict[str, object]:
    """The token `good` is accepted, as a tracker's account endpoint would answer it."""
    token = credentials.get(REFERENCE_TOKEN)
    if token is None or token.get_secret_value() != "good":
        raise ConnectionRefused("the token was refused")
    return {**bag, "account_id": "ref-bot"}


#: A connection with one setting, the tracker's site, and a connect step that records its bot.
REFERENCE_SETTINGS: Final = TrackerSettings(
    key="reference",
    fields=(SettingField("site_url", "Site URL", "url", True, "Where the tracker answers."),),
    check=_checked_bag,
    connect=_connected_bag,
)


def reference_entry(
    tracker: ReferenceTracker, *, settings: TrackerSettings | None = None
) -> TrackerEntry:
    """`tracker`'s registration. Its connection is `tracker` itself while `connected`, so every
    project bound to the reference kind reads and writes this one store."""

    async def connection(session: AsyncSession, project: Project) -> ReferenceTracker | None:
        del session, project
        return tracker if tracker.connected else None

    return TrackerEntry(
        kind=REFERENCE_KIND,
        name="Reference",
        keys=REFERENCE_KEYS,
        code_host=False,
        connection=REFERENCE_KIND,
        build=_built,
        failure=_failure,
        default_connection=connection,
        display=_display,
        webhook=ReferenceWebhook(),
        labels=_LABELS,
        max_assignees=tracker.max_assignees,
        credentials=_CREDENTIALS,
        webhook_credential=REFERENCE_WEBHOOK_SECRET,
        normalize_ref=normalize_ref,
        settings=settings,
        ref_label="Project key",
        ref_example="REF",
    )
