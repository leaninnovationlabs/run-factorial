"""What every tracker adapter must do, and what each must refuse: one suite, run over every adapter.

GitHub and GitLab run their real clients against the HTTP fakes of `tests.tracker_fakes`, and
Jira Data Center against `tests.jira_fake`; the reference tracker (`tests.reference_tracker`) is a
tracker that hosts no code. A tracker joins with one builder in `CONFORMING`,
`IssueBook -> Conformer`: it seeds its store and hands back its port, its registration, and the
keys and users the tests read. Nothing else here changes.

The admission and route tests need Postgres. A test whose capability a tracker lacks skips and
says why rather than pass vacuously: the webhook tests need a tracker's own webhook, so they run
only for a tracker that is not a code host, whose deliveries arrive on its own routes
(`test_github_factorial_webhook.py`, `test_gitlab_webhook.py`), and the connection check's
refusal runs only for a tracker whose check is its own.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.bindings import ForgePort, TrackerPerson, TrackerPort, marker_line
from orchestrator.adapters.labels import (
    LABEL_BLOCKED,
    LABEL_DONE,
    LABEL_EXIT,
    LABEL_INTERRUPTED,
    LABEL_WAITING,
    step_label,
)
from orchestrator.adapters.people import TRACKER_USERS_KEY
from orchestrator.adapters.registry import (
    HostFailure,
    TrackerEntry,
    registered_trackers,
    tracker_entry,
)
from orchestrator.adapters.state import CommentState, IssueState
from orchestrator.adapters.webhooks import TrackerWake, TrackerWebhook
from orchestrator.api.routes import webhooks as webhook_routes
from orchestrator.db.models import Event, Project, Ticket, TicketSource
from orchestrator.events.writer import _is_secretish
from orchestrator.github.contents import RepoContents
from orchestrator.github.host import GitHubForge, GitHubTracker
from orchestrator.gitlab.host import GitLabTracker
from orchestrator.jira.client import JIRA_ACCESS_TOKEN, JiraClient, JiraSettings
from orchestrator.jira.host import JiraTracker
from orchestrator.jira.webhook import SIGNATURE_HEADER as JIRA_SIGNATURE_HEADER
from orchestrator.worker.admission import admit_all, admit_issue
from orchestrator.worker.context import ProjectGitHub, ReconcileDeps
from orchestrator.worker.parked import GitHubParked, ParkedListings
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite, wiki_text
from tests.jira_fake import serve as serve_jira
from tests.reconcile_world import World, _build_world
from tests.reference_tracker import SIGNATURE_HEADER, ReferenceTracker, reference_entry, sign
from tests.tracker_entries import registered
from tests.tracker_fakes import GITLAB_ORIGIN, IssueBook, github_client, gitlab_client

#: The label `_build_world`'s lane admits on, beside an assignee.
ADMITTED: Final = "factorial:new"
#: What a person wrote on `key` and labelled it with.
TITLE: Final = "Add login"
BODY: Final = "Let people sign in with their work account."
PERSONS_LABEL: Final = "triage"
#: No user of any tracker here.
_STRANGER: Final = "mallory"
_SECRET: Final = "s3"
_PROSE: Final = "A paragraph a person wrote about the ticket, at length. " * 100
_CODE_HOST_ROUTES: Final = "a code host's deliveries arrive on its own routes"
#: How many issues GitHub's, GitLab's and Jira's clients read to a page of a listing.
_LISTING_PAGE: Final = 100
#: When the Jira fillers were opened: after every ticket a builder seeds.
_FILLED: Final = datetime(2026, 2, 1, tzinfo=UTC)

#: `(key, secret) -> (headers, body)`.
Delivery = Callable[[str, str], tuple[Mapping[str, str], bytes]]


@dataclass(frozen=True)
class Conformer:
    """One tracker over a seeded store.

    `key` is an open ticket of `ref`, `TITLE` with the body `BODY`, that a person labelled
    `PERSONS_LABEL` and assigned to `other_user`, with one comment, "first", by `user`.
    `closed_key` is a closed ticket of `ref` with no comment, label or assignee; `missing_key`
    parses under the grammar and names no ticket. `foreign_key` parses too and names an open
    ticket the tracker holds at `foreign_ref`, outside `ref`, labelled `ADMITTED` and assigned
    to `user`, so a tracker that read it as one of `ref`'s would have it admitted. A code host's
    issue numbers say nothing of their repository, so its builder gives one that is no issue of
    `ref` and no `foreign_ref`. `user` and `other_user` can be assigned, and neither is the
    tracker's bot.

    `settings` are the project settings the registration's display reads for the connection the
    builder made. `delivery(key, secret)` is what the tracker sends when a person edits `key`,
    prose and all, signed with `secret`; None for a tracker with no webhook of its own.
    `lists_parked` says whether `listed_ticket` serves a parked ticket from the tick's parked
    listing (`worker.parked.ParkedListings`); a tracker that lists none answers None, and the
    loop reads each of its tickets directly. `fill_past_a_page()` opens, as a person would, more
    tickets of `ref` than its listing reads in one page, newer than `key`, and says how many;
    None for a tracker whose listing is one read. `unreachable_ref` is a reference the
    connection serves nothing at; None for a code host, whose check answers ok whatever it is
    asked, since the repository access rows check its connection. `user_name` is what the
    tracker calls `user`; None for a code host, whose people are its logins. `serve`, given the
    test's monkeypatch, puts the tracker's fake in front of every client the test builds,
    including the ones the routes build from a stored connection.
    """

    tracker: TrackerPort
    entry: TrackerEntry
    ref: str
    key: str
    missing_key: str
    user: str
    other_user: str
    closed_key: str
    foreign_key: str
    foreign_ref: str | None = None
    settings: object = None
    delivery: Delivery | None = None
    lists_parked: bool = False
    fill_past_a_page: Callable[[], int] | None = None
    unreachable_ref: str | None = None
    user_name: str | None = None
    serve: Callable[[pytest.MonkeyPatch], None] | None = None


def _past_a_page(book: IssueBook) -> Callable[[], int]:
    def fill() -> int:
        count = _LISTING_PAGE + 1
        for n in range(count):
            # Far above every key the builder seeded, so `missing_key` stays missing.
            book.add(f"Filler {n}", key=str(1000 + n))
        return count

    return fill


def _numbered(
    book: IssueBook,
    tracker: TrackerPort,
    entry: TrackerEntry,
    *,
    settings: object = None,
    lists_parked: bool = False,
) -> Conformer:
    """GitHub's and GitLab's store: one repository's issues, keyed by number."""
    book.members.update(alice=7, bob=8)
    book.add("Done", key="11", state="closed")
    book.add(TITLE, BODY, key="12", labels={PERSONS_LABEL}, assignees=["bob"])
    book.comment("12", "first", author="alice")
    return Conformer(
        tracker,
        entry,
        book.repo,
        "12",
        missing_key="99",
        user="alice",
        other_user="bob",
        closed_key="11",
        foreign_key="98",
        settings=settings,
        lists_parked=lists_parked,
        fill_past_a_page=_past_a_page(book),
    )


def _github(book: IssueBook) -> Conformer:
    client = github_client(book)
    tracker = GitHubTracker(ProjectGitHub.over(client, RepoContents(client), bot_login=book.actor))
    return _numbered(book, tracker, tracker_entry("github"), lists_parked=True)


def _gitlab(book: IssueBook) -> Conformer:
    return _numbered(
        book,
        GitLabTracker(gitlab_client(book)),
        tracker_entry("gitlab"),
        settings={"gitlab": {"base_url": GITLAB_ORIGIN}},
    )


def _reference_delivery(key: str, secret: str) -> tuple[Mapping[str, str], bytes]:
    body = json.dumps(
        {"key": key, "action": "updated", "title": _PROSE, "description": _PROSE}
    ).encode()
    return {SIGNATURE_HEADER: sign(secret, body)}, body


def _reference(book: IssueBook) -> Conformer:
    # The book's own tables, so every adapter here keeps its tickets in an `IssueBook`.
    tracker = ReferenceTracker(
        tickets=book.tickets,
        comments=book.comments,
        palette=book.labels,
        opened=book.opened,
        projects={"REF", "OTHER"},
    )
    tracker.add("REF-11", title="Done", state="closed")
    tracker.add("REF-12", title=TITLE, body=BODY, labels={PERSONS_LABEL}, assignees=["acc-2"])
    tracker.add_comment("REF-12", "first", author="acc-1")
    tracker.add("OTHER-5", title="Elsewhere", labels={ADMITTED}, assignees=["acc-1"])
    return Conformer(
        tracker,
        reference_entry(tracker),
        "REF",
        "REF-12",
        missing_key="REF-99",
        user="acc-1",
        other_user="acc-2",
        closed_key="REF-11",
        foreign_key="OTHER-5",
        foreign_ref="OTHER",
        delivery=_reference_delivery,
        unreachable_ref="GONE",
        user_name="Alice Example",
    )


def _jira_delivery(key: str, secret: str) -> tuple[Mapping[str, str], bytes]:
    body = json.dumps(
        {
            "webhookEvent": "jira:issue_updated",
            "timestamp": 1767261600000,
            "issue": {
                "id": "10001",
                "key": key,
                "fields": {"summary": _PROSE, "description": _PROSE},
            },
        }
    ).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {JIRA_SIGNATURE_HEADER: f"sha256={digest}"}, body


def _jira(book: IssueBook) -> Conformer:
    del book
    site = JiraSite(projects={"ABC", "OTHER"})
    # What `_connect` stores as the token, so the connection route's check passes.
    site.tokens.add(f"{JIRA_ACCESS_TOKEN.lower()}-value")
    site.add("ABC-11", title="Done", status_category="done")
    site.add("ABC-12", title=TITLE, body=wiki_text(BODY), labels={PERSONS_LABEL}, assignee="bob")
    site.comment("ABC-12", wiki_text("first"), author="alice")
    site.add("OTHER-5", title="Elsewhere", labels={ADMITTED}, assignee="alice")
    bag = {"base_url": JIRA_BASE, "account": BOT}
    client = JiraClient(
        JiraSettings(base_url=JIRA_BASE, token=SecretStr(JIRA_TOKEN), account=BOT)
    )

    def fill() -> int:
        count = _LISTING_PAGE + 1
        for n in range(count):
            # Far above every key seeded, and opened after `key`, as the listing's order needs.
            site.add(f"ABC-{1000 + n}", title=f"Filler {n}", created=_FILLED)
        return count

    return Conformer(
        JiraTracker(client),
        tracker_entry("jira"),
        "ABC",
        "ABC-12",
        missing_key="ABC-99",
        user="alice",
        other_user="bob",
        closed_key="ABC-11",
        foreign_key="OTHER-5",
        foreign_ref="OTHER",
        settings={"jira": bag},
        delivery=_jira_delivery,
        fill_past_a_page=fill,
        unreachable_ref="GONE",
        user_name="Alice Example",
        serve=partial(serve_jira, site),
    )


CONFORMING: list[Callable[[IssueBook], Conformer]] = [_github, _gitlab, _reference, _jira]


def _named(build: Callable[[IssueBook], Conformer]) -> str:
    return build.__name__.removeprefix("_")


@pytest.fixture(params=CONFORMING, ids=_named)
def conformer(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Conformer]:
    """A tracker over a fresh store, registered for the test when it ships unregistered."""
    built: Conformer = request.param(IssueBook())
    if built.serve is not None:
        built.serve(monkeypatch)
    shipped = built.entry.kind in registered_trackers()
    with nullcontext() if shipped else registered(built.entry):
        yield built


def test_the_tracker_is_its_registration(conformer: Conformer) -> None:
    tracker, entry = conformer.tracker, conformer.entry
    assert tracker_entry(entry.kind) is entry
    assert (tracker.kind, tracker.keys) == (entry.kind, entry.keys)
    assert tracker.label_rule == entry.labels
    assert tracker.max_assignees == entry.max_assignees


def test_the_registration_keeps_a_reference_as_it_is_written(conformer: Conformer) -> None:
    """A ref is spelt `<reference>#<key>` (`api.services.refs`), and that grammar cannot read a
    `#` or whitespace back out of either part."""
    normalize = conformer.entry.normalize_ref
    assert normalize(conformer.ref) == conformer.ref
    with pytest.raises(ValueError):
        normalize("")
    spelt = (conformer.ref, conformer.key, conformer.closed_key, conformer.missing_key)
    assert [text for text in spelt if re.search(r"[#\s]", text)] == []


def test_a_tracker_that_is_not_a_code_host_stores_a_credential(conformer: Conformer) -> None:
    """Its connection is set on Tickets, not on Git source, and is only what it stores."""
    assert conformer.entry.code_host or conformer.entry.credentials


async def test_observe_reads_the_ticket_and_its_conversation(conformer: Conformer) -> None:
    view = conformer.tracker.observe(conformer.ref, conformer.key)
    assert (await view.issue()).key == conformer.key
    assert [c.body for c in await view.issue_comments()] == ["first"]
    assert [
        c.body for c in await conformer.tracker.ticket_comments(conformer.ref, conformer.key)
    ] == ["first"]


async def test_a_read_gives_the_ticket_s_text_and_state(conformer: Conformer) -> None:
    tracker, ref, key = conformer.tracker, conformer.ref, conformer.key
    for read in (await tracker.ticket(ref, key), await tracker.observe(ref, key).issue()):
        assert read is not None
        assert (read.key, read.title, read.body, read.state) == (key, TITLE, BODY, "open")


async def test_comments_carry_an_aware_time_and_their_author(conformer: Conformer) -> None:
    """The loop compares a comment's `created_at` with an aware cutoff and sets the bot's own
    comments apart by `author == bot_login` (`worker.interrupts`), so a person's steer is never
    taken for the bot's notice, nor the bot's notice for a steer."""
    tracker, ref, key = conformer.tracker, conformer.ref, conformer.key
    await tracker.writes(ref).comment(key, "hello")
    first, written = await tracker.ticket_comments(ref, key)
    for comment in (first, written):
        assert datetime.fromisoformat(comment.created_at).utcoffset() is not None
    assert written.author == tracker.bot_login
    assert not tracker.is_delivery_author(first.author)


async def test_writes_round_trip_through_a_read(conformer: Conformer) -> None:
    tracker, ref = conformer.tracker, conformer.ref
    writes = tracker.writes(ref)
    await writes.set_labels(conformer.key, ["factorial:plan", "bug"])
    await writes.set_assignees(conformer.key, [conformer.user])
    await writes.comment(conformer.key, "hello")
    await writes.close(conformer.key)
    ticket = await tracker.ticket(ref, conformer.key)
    assert ticket is not None and ticket.key == conformer.key
    assert ticket.labels == {"factorial:plan", "bug"}
    assert (ticket.assignees, ticket.state) == ((conformer.user,), "closed")
    comments = await tracker.ticket_comments(ref, conformer.key)
    assert [c.body for c in comments] == ["first", "hello"]
    assert tracker.is_delivery_author(comments[-1].author)
    # Read back alone, a write to another ticket that the read also lands on would pass.
    neighbour = await tracker.ticket(ref, conformer.closed_key)
    assert neighbour is not None and neighbour.key == conformer.closed_key
    assert (neighbour.labels, neighbour.assignees) == (frozenset(), ())
    assert list(await tracker.ticket_comments(ref, conformer.closed_key)) == []


async def test_a_write_replaces_what_the_ticket_carried(conformer: Conformer) -> None:
    """The loop writes a ticket's whole label set, a person's labels kept in it, and its whole
    assignee list (design.md §4), so a write that added would never take a status label or an
    assignee off. A label or assignee the write leaves out is gone after it, and an empty list
    leaves the ticket with nobody."""
    tracker, ref, key = conformer.tracker, conformer.ref, conformer.key
    writes = tracker.writes(ref)
    seeded = await tracker.ticket(ref, key)
    assert seeded is not None
    assert (seeded.labels, seeded.assignees) == ({PERSONS_LABEL}, (conformer.other_user,))

    await writes.set_labels(key, ["factorial:plan"])
    await writes.set_assignees(key, [conformer.user])
    written = await tracker.ticket(ref, key)
    await writes.set_assignees(key, [])
    cleared = await tracker.ticket(ref, key)

    assert written is not None and cleared is not None
    assert (written.labels, written.assignees) == ({"factorial:plan"}, (conformer.user,))
    assert (cleared.labels, cleared.assignees) == ({"factorial:plan"}, ())


async def _refused(conformer: Conformer, write: Callable[[], Awaitable[object]]) -> object:
    """How the tracker refused `write`, as its registration reads the error; "taken" if not."""
    try:
        await write()
    except Exception as exc:
        return conformer.entry.failure(exc) or repr(exc)
    return "taken"


def _every_write(conformer: Conformer, key: str) -> dict[str, Callable[[], Awaitable[object]]]:
    writes = conformer.tracker.writes(conformer.ref)
    return {
        "set_labels": lambda: writes.set_labels(key, ["bug"]),
        "set_assignees": lambda: writes.set_assignees(key, [conformer.other_user]),
        "comment": lambda: writes.comment(key, "hello"),
        "close": lambda: writes.close(key),
    }


async def test_a_write_to_a_missing_ticket_is_refused_as_not_found(conformer: Conformer) -> None:
    attempts = _every_write(conformer, conformer.missing_key)
    refusals = {name: await _refused(conformer, write) for name, write in attempts.items()}
    assert refusals == dict.fromkeys(attempts, HostFailure(404))


async def _foreign(conformer: Conformer) -> tuple[IssueState | None, list[CommentState]]:
    """The foreign ticket and its conversation, read where the tracker holds it."""
    if conformer.foreign_ref is None:
        return None, []
    tracker, ref, key = conformer.tracker, conformer.foreign_ref, conformer.foreign_key
    return await tracker.ticket(ref, key), list(await tracker.ticket_comments(ref, key))


async def test_a_write_to_a_ticket_outside_the_source_is_refused(conformer: Conformer) -> None:
    """The key parses, so only the source's reference keeps the write off a ticket the project
    does not own."""
    before = await _foreign(conformer)
    attempts = _every_write(conformer, conformer.foreign_key)
    taken = [
        name for name, write in attempts.items() if await _refused(conformer, write) == "taken"
    ]
    assert taken == []
    assert await _foreign(conformer) == before


async def test_a_missing_ticket_reads_as_none(conformer: Conformer) -> None:
    assert await conformer.tracker.ticket(conformer.ref, conformer.missing_key) is None


async def test_a_ticket_outside_the_source_is_none_of_its_tickets(conformer: Conformer) -> None:
    assert await conformer.tracker.ticket(conformer.ref, conformer.foreign_key) is None


def test_keys_round_trip_through_a_branch(conformer: Conformer) -> None:
    keys = conformer.entry.keys
    assert keys.parse(keys.display(conformer.key)) == conformer.key
    assert keys.in_branch(f"spec/{conformer.key}-add-login") == conformer.key


def _misspellings(key: str) -> tuple[str, ...]:
    return ("", f" {key}", f"{key} ", f"{key}\n", f"0{key}", f"{key}-1", "x" * 65)


def test_a_key_of_the_source_is_in_it(conformer: Conformer) -> None:
    assert conformer.entry.keys.in_source(conformer.key, conformer.ref)
    assert conformer.entry.keys.in_source(conformer.closed_key, conformer.ref)


def test_a_key_outside_the_source_is_not_in_it(conformer: Conformer) -> None:
    if conformer.foreign_ref is None:
        pytest.skip("a numeric key is always addressed inside the source's repository")
    keys = conformer.entry.keys
    assert keys.parse(conformer.foreign_key) == conformer.foreign_key
    assert not keys.in_source(conformer.foreign_key, conformer.ref)


def test_keys_refuse_every_other_spelling(conformer: Conformer) -> None:
    keys, key = conformer.entry.keys, conformer.key
    assert [text for text in _misspellings(key) if keys.parse(text) is not None] == []
    branches = (key, f"spec/{key}x-add-login", "spec/add-login")
    assert [branch for branch in branches if keys.in_branch(branch) is not None] == []


async def test_a_key_the_grammar_refuses_is_never_read_as_a_ticket(conformer: Conformer) -> None:
    read: list[str] = []
    for text in _misspellings(conformer.key):
        try:
            ticket = await conformer.tracker.ticket(conformer.ref, text)
        except ValueError:
            ticket = None
        if ticket is not None:
            read.append(text)
    assert read == []


async def test_creation_finds_its_marked_ticket(conformer: Conformer) -> None:
    tracker, ref = conformer.tracker, conformer.ref
    since = datetime.now(UTC)
    created = await tracker.create_ticket(
        ref,
        title="New",
        body=f"Asked for in a chat.\n{marker_line('m-1')}",
        labels=[ADMITTED],
        assignees=[conformer.user],
    )
    assert conformer.entry.keys.parse(created.key) == created.key
    assert (created.labels, created.assignees) == ({ADMITTED}, (conformer.user,))
    assert await tracker.ticket(ref, created.key) == created
    found = await tracker.find_marked(ref, "m-1", creator=tracker.bot_login, since=since)
    assert found is not None and found.key == created.key
    assert await tracker.find_marked(ref, "m-1", creator=conformer.user, since=since) is None
    assert await tracker.find_marked(ref, "m-2", creator=tracker.bot_login, since=since) is None


async def test_creation_finds_the_first_marked_ticket_since_it_began(
    conformer: Conformer,
) -> None:
    """A create that never recorded its ticket finds it by its marker: the earliest of the
    bot's marked tickets since the create began. One from before then is an older create's,
    and a later one is a copy."""
    tracker, ref = conformer.tracker, conformer.ref
    body = f"Asked for in a chat.\n{marker_line('m-1')}"

    async def create() -> IssueState:
        return await tracker.create_ticket(ref, title="New", body=body, labels=[], assignees=[])

    await create()
    since = datetime.now(UTC)
    first = await create()
    await create()

    found = await tracker.find_marked(ref, "m-1", creator=tracker.bot_login, since=since)
    assert found is not None and found.key == first.key


async def test_candidates_are_open_tickets(conformer: Conformer) -> None:
    tracker = conformer.tracker
    assert [ticket.key for ticket in await tracker.candidates(conformer.ref)] == [conformer.key]
    closed = await tracker.ticket(conformer.ref, conformer.closed_key)
    assert closed is not None and (closed.key, closed.state) == (conformer.closed_key, "closed")


async def test_a_listed_ticket_is_the_ticket_a_read_gives(conformer: Conformer) -> None:
    """Admission judges a ticket first on the listing (`worker.admission._decide`), so a listed
    ticket carries what a read of it does. A listing read in pages is read to its end."""
    tracker, ref, key = conformer.tracker, conformer.ref, conformer.key
    filled = conformer.fill_past_a_page() if conformer.fill_past_a_page is not None else 0
    writes = tracker.writes(ref)
    await writes.set_labels(key, [ADMITTED])
    await writes.set_assignees(key, [conformer.user])

    listed = await tracker.candidates(ref)
    read = await tracker.ticket(ref, key)

    assert read is not None
    assert [ticket for ticket in listed if ticket.key == key] == [read]
    assert len(listed) == 1 + filled


async def test_with_nothing_listed_or_held_a_ticket_is_read_directly(
    conformer: Conformer,
) -> None:
    tracker, ref = conformer.tracker, conformer.ref
    assert await tracker.listed_ticket(ref, conformer.key, [ADMITTED], None) is None
    assert tracker.hold_until(ref) is None
    assert list(tracker.media_refs("Words and no picture.")) == []


async def test_a_parked_listing_serves_only_the_ticket_it_lists(conformer: Conformer) -> None:
    """The listing the loop hands every tracker. One that lists parked tickets serves the parked
    one from it, and a ticket the listing does not hold misses and reads for itself."""
    tracker, ref = conformer.tracker, conformer.ref
    await tracker.writes(ref).set_labels(conformer.key, [LABEL_BLOCKED])
    listings = ParkedListings(GitHubParked)

    parked = await tracker.listed_ticket(ref, conformer.key, [LABEL_BLOCKED], listings)
    unlisted = await tracker.listed_ticket(ref, conformer.closed_key, [LABEL_BLOCKED], listings)

    if conformer.lists_parked:
        assert parked is not None
        assert (parked.key, parked.labels) == (conformer.key, {LABEL_BLOCKED})
    else:
        assert parked is None
    assert unlisted is None


def test_ticket_href_is_the_displays(conformer: Conformer) -> None:
    display = conformer.entry.display
    assert display is not None
    href = conformer.tracker.ticket_href(conformer.ref, conformer.key)
    assert href == display(conformer.ref, conformer.settings).ticket_href(conformer.key)


def test_the_bot_is_a_delivery_author_and_a_person_is_not(conformer: Conformer) -> None:
    tracker = conformer.tracker
    assert tracker.bot_login and tracker.is_delivery_author(tracker.bot_login)
    assert not tracker.is_delivery_author(conformer.user)


async def test_only_a_user_of_the_tracker_is_assignable(conformer: Conformer) -> None:
    assert await conformer.tracker.assignable(conformer.ref, conformer.user)
    assert not await conformer.tracker.assignable(conformer.ref, _STRANGER)


def test_every_status_label_fits_the_label_rule(conformer: Conformer) -> None:
    rule = conformer.tracker.label_rule
    for label in (
        LABEL_BLOCKED,
        LABEL_INTERRUPTED,
        LABEL_WAITING,
        LABEL_EXIT,
        LABEL_DONE,
        step_label("spec_review_gate"),
    ):
        assert rule.refuses(label) is None
    assert rule.refuses("x" * (rule.max_chars + 1)) is not None


async def test_a_label_is_defined_once(conformer: Conformer) -> None:
    tracker, ref = conformer.tracker, conformer.ref
    if tracker.label_rule.defined_on_use:
        pytest.skip("labels are defined by the first ticket that carries them")
    for _ in range(2):
        await tracker.create_label(ref, "factorial:plan", "1d76db", "Plan")
    assert "factorial:plan" in await tracker.labels(ref)


async def test_creating_a_label_defined_on_use_writes_nothing(conformer: Conformer) -> None:
    """Nothing asks such a tracker to define a label, and when something does it returns
    without a write: there is no palette to add to."""
    tracker, ref = conformer.tracker, conformer.ref
    if not tracker.label_rule.defined_on_use:
        pytest.skip("this tracker keeps a palette of defined labels")
    await tracker.create_label(ref, "factorial:plan", "1d76db", "Plan")


def _named_user(conformer: Conformer) -> str:
    if conformer.user_name is None:
        pytest.skip("a code host's people are its logins, which a person types")
    return conformer.user_name


async def test_people_found_are_people_who_can_be_assigned(conformer: Conformer) -> None:
    name = _named_user(conformer)
    tracker, ref = conformer.tracker, conformer.ref

    found = await tracker.find_people(ref, name[:3].lower())

    assert TrackerPerson(conformer.user, name) in found
    assert len(found) <= 20
    for person in found:
        assert await tracker.assignable(ref, person.id), person


async def test_people_are_named_by_id(conformer: Conformer) -> None:
    name = _named_user(conformer)

    named = await conformer.tracker.name_people(conformer.ref, [conformer.user, "nobody-at-all"])

    assert named == {conformer.user: name}


async def test_a_code_host_names_nobody(conformer: Conformer) -> None:
    """Its people are its logins, so there is nobody to look up, and the routes refuse first."""
    if not conformer.entry.code_host:
        pytest.skip("this tracker's people are ids nobody types")
    assert await conformer.tracker.find_people(conformer.ref, "a") == ()
    assert await conformer.tracker.name_people(conformer.ref, [conformer.user]) == {}


def test_a_tracker_that_is_not_a_code_host_has_a_webhook(conformer: Conformer) -> None:
    assert (conformer.entry.webhook is None) == conformer.entry.code_host
    assert (conformer.delivery is None) == (conformer.entry.webhook is None)


def _webhook(conformer: Conformer) -> tuple[TrackerWebhook, Delivery]:
    if conformer.delivery is None or conformer.entry.webhook is None:
        pytest.skip(_CODE_HOST_ROUTES)
    return conformer.entry.webhook, conformer.delivery


def test_a_delivery_verifies_with_its_own_secret_alone(conformer: Conformer) -> None:
    """Anyone can POST to the tracker's URL, so a signature that is missing, garbled, not ASCII,
    or made with another secret verifies nothing, and neither does an empty secret. A refusal
    is a False, never an exception."""
    webhook, delivery = _webhook(conformer)
    headers, body = delivery(conformer.key, _SECRET)
    assert webhook.verify(headers, body, _SECRET) is True

    other, _ = delivery(conformer.key, "another")
    keyless, _ = delivery(conformer.key, "")
    forged: list[Mapping[str, str]] = [
        {},
        other,
        {name: "garbled" for name in headers},
        {name: "sha256=" + "é" * 64 for name in headers},
        {name: "☃" for name in headers},
    ]
    assert [given for given in forged if webhook.verify(given, body, _SECRET) is not False] == []
    assert webhook.verify(keyless, body, "") is False


def test_a_delivery_names_its_ticket_and_junk_names_none(conformer: Conformer) -> None:
    webhook, delivery = _webhook(conformer)
    headers, body = delivery(conformer.key, _SECRET)
    assert webhook.read(headers, body).key == conformer.key
    for junk in (b"", b"not json", b"\xff\xfe", b"[" * 100_000, b"[]", b"null", b"{}"):
        wake = webhook.read(headers, junk)
        assert isinstance(wake, TrackerWake) and wake.key is None, junk[:20]


async def test_check_reports_a_reachable_connection(conformer: Conformer) -> None:
    assert (await conformer.tracker.check(conformer.ref)).state == "ok"


async def test_check_does_not_vouch_for_a_reference_it_cannot_reach(conformer: Conformer) -> None:
    """Readiness shows the verdict, so an ok for a reference the connection serves nothing at
    would pass a project whose every read will fail. Raising is a verdict too
    (`TrackerPort.check`)."""
    if conformer.unreachable_ref is None:
        assert conformer.entry.code_host, "only a code host's check answers ok for anything"
        pytest.skip("a code host's connection is checked by its repository access rows")
    try:
        state = (await conformer.tracker.check(conformer.unreachable_ref)).state
    except Exception as exc:
        state = repr(exc)
    assert state != "ok"


def test_the_credential_is_withheld(conformer: Conformer) -> None:
    assert conformer.tracker.withheld_secrets == conformer.entry.credentials


def test_a_tracker_that_does_not_close_on_merge_writes_no_closing_line(
    conformer: Conformer,
) -> None:
    line = conformer.entry.keys.pr_reference(conformer.key).closing_line
    assert (line is not None) == conformer.tracker.closes_on_merge


async def test_an_inert_comment_runs_none_of_the_trackers_commands(conformer: Conformer) -> None:
    """A comment posted as Factorial's account would run any command written in it as Factorial:
    a label, an assignee or a close. Posted in the tracker's inert form, the ticket keeps what it
    carried, and the comment is stored as sent, its marker line intact."""
    tracker, ref, key = conformer.tracker, conformer.ref, conformer.key
    before = await tracker.ticket(ref, key)
    body = (
        f"## Verdict\n/label ~x\n  /close\n\t/unlabel ~{PERSONS_LABEL}\n"
        f"/assign @{conformer.user}\nok\n```\n/keep\n```"
    )
    await tracker.writes(ref).comment(key, tracker.inert_comment(body))
    after = await tracker.ticket(ref, key)
    assert before is not None and after is not None
    assert (after.labels, after.assignees, after.state) == (
        before.labels,
        before.assignees,
        before.state,
    )
    posted = (await tracker.ticket_comments(ref, key))[-1]
    assert posted.body == tracker.inert_comment(body)
    assert posted.body.split("\n")[0] == "## Verdict"


# --------------------------------------------------------------------------- admission and route


async def _tracker_world(
    maker: async_sessionmaker[AsyncSession], conformer: Conformer
) -> tuple[World, ReconcileDeps]:
    """`_build_world`'s project, active, with its tickets on the conformer's tracker at `ref`
    and `user` as the world's owner. The code stays on the world's GitHub even when the tracker
    is GitLab: admission reads no code."""
    world = await _build_world(maker, admit=False)
    async with world.sessions() as session:
        project = await session.get_one(Project, world.project_id)
        project.active = True
        project.settings = {
            **project.settings,
            "forge": "github",
            TRACKER_USERS_KEY: {"operator": conformer.user},
        }
        source = await session.scalar(
            select(TicketSource).where(TicketSource.project_id == project.id)
        )
        assert source is not None
        source.kind = conformer.entry.kind
        source.external_ref = conformer.ref

    forge = GitHubForge(world.project_github)

    async def tracker(session: AsyncSession, project: Project) -> TrackerPort:
        del session, project
        return conformer.tracker

    async def code(session: AsyncSession, project: Project) -> ForgePort:
        del session, project
        return forge

    forge_kind = conformer.entry.kind if conformer.entry.code_host else "github"
    deps = replace(world.deps, trackers={conformer.entry.kind: tracker}, forges={forge_kind: code})
    return world, deps


@pytest.fixture
async def tracker_world(
    maker: async_sessionmaker[AsyncSession], conformer: Conformer
) -> AsyncIterator[tuple[World, ReconcileDeps]]:
    """`_tracker_world`, inactive again once the test ends: an admission pass in a later test on
    this worker reads every active project."""
    world, deps = await _tracker_world(maker, conformer)
    yield world, deps
    async with world.sessions() as session:
        (await session.get_one(Project, world.project_id)).active = False


async def _admitted(world: World) -> list[str]:
    async with world.sessions() as session:
        keys = await session.scalars(
            select(Ticket.external_key).where(Ticket.project_id == world.project_id)
        )
        return list(keys)


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_admission_takes_only_the_source_s_own_ticket(
    conformer: Conformer, tracker_world: tuple[World, ReconcileDeps]
) -> None:
    """A wake names a key and nothing vouches for it, so admission reads it through the tracker
    at the source's reference. The foreign ticket would pass the lane's entry rule; only the
    source's own ticket, made ready the same way, is admitted."""
    world, deps = tracker_world
    writes = conformer.tracker.writes(conformer.ref)
    await writes.set_labels(conformer.key, [ADMITTED])
    await writes.set_assignees(conformer.key, [conformer.user])

    for key in (conformer.foreign_key, conformer.key):
        await admit_issue(world.sessions, deps, world.project_id, key)

    assert await _admitted(world) == [conformer.key]


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_admission_takes_a_ready_ticket_from_the_listing(
    conformer: Conformer, tracker_world: tuple[World, ReconcileDeps]
) -> None:
    """The pass that admits with no wake at all: it lists the source's open tickets and admits
    the one the lane's entry rule takes."""
    world, deps = tracker_world
    writes = conformer.tracker.writes(conformer.ref)
    await writes.set_labels(conformer.key, [ADMITTED])
    await writes.set_assignees(conformer.key, [conformer.user])

    await admit_all(world.sessions, deps)

    assert await _admitted(world) == [conformer.key]


async def _connect(
    client: AsyncClient, auth: dict[str, str], world: World, conformer: Conformer
) -> None:
    """Store the tracker's connection as an operator does, its webhook credential `_SECRET` and
    its settings the ones the builder made."""
    entry = conformer.entry
    values = {
        name: _SECRET if name == entry.webhook_credential else f"{name.lower()}-value"
        for name in entry.credentials
    }
    given: dict[str, object] = {"values": values}
    if entry.settings is not None and isinstance(conformer.settings, dict):
        given["settings"] = conformer.settings.get(entry.settings.key)
    answer = await client.put(
        f"/api/projects/{world.project_id}/tracker-connection", headers=auth, json=given
    )
    assert answer.status_code == 200, answer.text


@pytest.fixture
def no_wakes(monkeypatch: pytest.MonkeyPatch) -> None:
    """No worker listens here, so a delivery's wakes go nowhere."""

    async def wake_nothing(session: AsyncSession, *_: object, **__: object) -> None:
        del session

    for wake in ("wake_admission", "wake_ticket", "wake_fleet"):
        monkeypatch.setattr(webhook_routes, wake, wake_nothing)


def _bounded(fact: Any) -> bool:
    if isinstance(fact, str):
        return len(fact) <= webhook_routes._FACT_MAX
    return fact is None or isinstance(fact, bool | int | float)


async def _deliveries(world: World) -> list[Event]:
    async with world.sessions() as session:
        rows = await session.scalars(
            select(Event).where(
                Event.project_id == world.project_id, Event.type == "webhook_received"
            )
        )
        return list(rows)


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("master_key", "no_wakes")
async def test_a_delivery_records_bounded_facts_and_no_credential_name(
    conformer: Conformer,
    tracker_world: tuple[World, ReconcileDeps],
    client: AsyncClient,
    auth: dict[str, str],
) -> None:
    """The audit row keeps what the tracker's `read` gives, so its facts are as short as a code
    host's, and none is named as a credential would be: the event log refuses such a name."""
    if conformer.delivery is None:
        pytest.skip(_CODE_HOST_ROUTES)
    world, _ = tracker_world
    await _connect(client, auth, world, conformer)
    headers, body = conformer.delivery(conformer.key, _SECRET)

    answer = await client.post(
        f"/webhooks/trackers/{conformer.entry.kind}/projects/{world.project_id}",
        content=body,
        headers=dict(headers),
    )

    assert answer.status_code == 202, answer.text
    [row] = await _deliveries(world)
    facts = {name: fact for name, fact in row.details.items() if name not in ("tracker", "woke")}
    assert facts, "the sample delivery recorded no fact, so nothing here was checked"
    assert [name for name in facts if _is_secretish(name)] == []
    assert [name for name, fact in facts.items() if not _bounded(fact)] == []


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("master_key", "no_wakes")
async def test_a_delivery_signed_with_another_secret_is_refused(
    conformer: Conformer,
    tracker_world: tuple[World, ReconcileDeps],
    client: AsyncClient,
    auth: dict[str, str],
) -> None:
    if conformer.delivery is None:
        pytest.skip(_CODE_HOST_ROUTES)
    world, _ = tracker_world
    await _connect(client, auth, world, conformer)
    headers, body = conformer.delivery(conformer.key, "another")

    answer = await client.post(
        f"/webhooks/trackers/{conformer.entry.kind}/projects/{world.project_id}",
        content=body,
        headers=dict(headers),
    )

    assert answer.status_code == 401, answer.text
    assert await _deliveries(world) == []
