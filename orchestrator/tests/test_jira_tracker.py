"""The Jira Data Center port: an issue, its comments, the open listing, the connection's own
check, the people it can assign, the labels its issues carry, and the writes. Every request goes
to `jira_fake.JiraSite`, which refuses one it does not know."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from orchestrator.adapters.bindings import (
    MarkerUnconfirmed,
    TrackerCheck,
    TrackerPerson,
    marker_line,
)
from orchestrator.adapters.state import IssueState
from orchestrator.jira import client as jira_client
from orchestrator.jira import host as jira_host
from orchestrator.jira.client import (
    JIRA_ACCESS_TOKEN,
    JIRA_WEBHOOK_SECRET,
    JiraClient,
    JiraError,
    JiraSettings,
)
from orchestrator.jira.host import JiraTracker
from orchestrator.jira.keys import JIRA_KEYS
from orchestrator.jira.wiki import markdown_to_wiki, normalized
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite, wiki_text

pytestmark = pytest.mark.asyncio(loop_scope="session")

_OPEN_JQL = 'project = "ABC" AND statusCategory != Done ORDER BY created ASC, key ASC'
_SEEDED = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
_REVOKED = (
    "Jira refused the personal access token. It may have expired: make a new one and save the "
    "Jira connection again."
)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[JiraSite]:
    site = JiraSite()
    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    yield site


@pytest.fixture
def sent(site: JiraSite, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, Any]]:
    """Each request's method, path and JSON body, on its way to `site`."""
    seen: list[tuple[str, str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        return site.transport().handle_request(request)

    monkeypatch.setattr(jira_client, "http_transport", lambda: httpx.MockTransport(answer))
    return seen


def _done(tid: str, name: str, fields: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": tid,
        "name": name,
        "to": {"name": "Closed", "statusCategory": {"key": "done"}},
        "fields": fields or {},
    }


_START = {
    "id": "11",
    "name": "Start",
    "to": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
    "fields": {},
}


def _tracker(
    *, issue_type: str = "Task", close_transition: str | None = None, base: str = JIRA_BASE
) -> JiraTracker:
    return JiraTracker(
        JiraClient(
            JiraSettings(
                base_url=base,
                token=SecretStr(JIRA_TOKEN),
                account=BOT,
                issue_type=issue_type,
                close_transition=close_transition,
            )
        )
    )


async def test_a_read_gives_text_state_labels_and_assignee(site: JiraSite) -> None:
    site.add(
        "ABC-1",
        title="Sign in",
        body=wiki_text("Let people *sign in*."),
        labels={"factorial:new"},
        assignee="alice",
    )
    site.add("ABC-2", title="Empty")

    issue = await _tracker().ticket("ABC", "ABC-1")
    empty = await _tracker().ticket("ABC", "ABC-2")

    assert issue == IssueState(
        key="ABC-1",
        title="Sign in",
        body="Let people **sign in**.",
        state="open",
        labels=frozenset({"factorial:new"}),
        assignees=("alice",),
    )
    assert empty is not None
    assert (empty.body, empty.assignees, empty.labels) == ("", (), frozenset())


async def test_a_done_category_reads_closed(site: JiraSite) -> None:
    site.add("ABC-1", title="Shipped", status_category="done").status = "Shipped"
    site.add("ABC-2", title="Started", status_category="indeterminate")

    shipped = await _tracker().ticket("ABC", "ABC-1")
    started = await _tracker().ticket("ABC", "ABC-2")

    assert shipped is not None and shipped.state == "closed"
    assert started is not None and started.state == "open"


async def test_a_missing_issue_reads_none(site: JiraSite) -> None:
    assert await _tracker().ticket("ABC", "ABC-9") is None


async def test_a_foreign_key_reads_none_without_a_call(site: JiraSite) -> None:
    site.projects.add("XYZ")
    site.add("XYZ-1", title="Elsewhere")
    tracker = _tracker()

    foreign = await tracker.ticket("ABC", "XYZ-1")
    with pytest.raises(ValueError):
        await tracker.ticket("ABC", "abc-1")
    with pytest.raises(ValueError):
        tracker.observe("ABC", "ABC-0")
    with pytest.raises(ValueError):
        tracker.observe("ABC", "XYZ-1")

    assert foreign is None
    assert site.calls == []


async def test_a_moved_issue_reads_under_its_new_key(site: JiraSite) -> None:
    site.projects.add("XYZ")
    site.add("ABC-12", title="Moved")
    site.move("ABC-12", "XYZ-3")

    issue = await _tracker().ticket("ABC", "ABC-12")

    assert issue is not None and issue.key == "XYZ-3"


async def test_comments_page_in_order_with_aware_times(site: JiraSite) -> None:
    site.add("ABC-1", title="Talked about")
    for index in range(150):
        site.comment(
            "ABC-1",
            wiki_text(f"comment {index}"),
            author="bob" if index % 2 else "alice",
            created=_SEEDED + timedelta(minutes=index),
        )

    comments = await _tracker().ticket_comments("ABC", "ABC-1")

    assert [comment.body for comment in comments] == [f"comment {i}" for i in range(150)]
    assert comments[0].created_at == "2026-01-01T10:00:00.000+00:00"
    assert (comments[0].author, comments[1].author) == ("alice", "bob")
    assert all(isinstance(comment.id, int) for comment in comments)
    assert site.calls.count(("GET", "/rest/api/2/issue/ABC-1/comment")) == 2


async def test_a_view_reads_each_thing_once(site: JiraSite) -> None:
    site.add("ABC-1", title="Once")
    site.comment("ABC-1", wiki_text("hi"), author="alice")
    view = _tracker().observe("ABC", "ABC-1")

    first = await view.issue()
    again = await view.issue()
    comments = await view.issue_comments()
    await view.issue_comments()

    assert first is again
    assert [comment.body for comment in comments] == ["hi"]
    assert site.calls == [
        ("GET", "/rest/api/2/issue/ABC-1"),
        ("GET", "/rest/api/2/issue/ABC-1/comment"),
    ]


async def test_a_missing_issue_raises_in_a_view(site: JiraSite) -> None:
    with pytest.raises(JiraError) as raised:
        await _tracker().observe("ABC", "ABC-9").issue()

    assert raised.value.status == 404


async def test_images_read_against_the_issue_s_attachments(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured", body=wiki_text("See the shot.", "!shot.png!"))
    shot = site.attach("ABC-1", "shot.png", b"png")
    site.comment("ABC-1", "!shot.png|thumbnail!", author="alice")
    site.add("ABC-2", title="Twice", body="!dup.png!")
    site.attach("ABC-2", "dup.png", b"one")
    site.attach("ABC-2", "dup.png", b"two")
    view = _tracker().observe("ABC", "ABC-1")

    issue = await view.issue()
    comments = await view.issue_comments()
    twice = await _tracker().ticket("ABC", "ABC-2")

    image = f"![shot.png]({JIRA_BASE}/secure/attachment/{shot['id']}/shot.png)"
    assert issue.body == f"See the shot.\n\n{image}"
    assert comments[0].body == image
    assert site.calls.count(("GET", "/rest/api/2/issue/ABC-1")) == 1
    assert twice is not None and twice.body == "(image: dup.png)"


async def test_candidates_read_every_page_with_the_exact_jql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = JiraSite()
    for number in range(1, 251):
        site.add(f"ABC-{number}", title=f"Open {number}", created=_SEEDED)
    for number in range(251, 254):
        site.add(f"ABC-{number}", title=f"Done {number}", status_category="done")
    searched: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search"):
            searched.append(json.loads(request.content))
        return site.transport().handle_request(request)

    monkeypatch.setattr(jira_client, "http_transport", lambda: httpx.MockTransport(answer))

    found = await _tracker().candidates("ABC")

    assert [issue.key for issue in found] == [f"ABC-{number}" for number in range(1, 251)]
    assert [body["jql"] for body in searched] == [_OPEN_JQL] * 3
    assert [(body["startAt"], body["maxResults"]) for body in searched] == [
        (0, 100),
        (100, 100),
        (200, 100),
    ]
    assert set(searched[0]["fields"]) >= {"summary", "description", "status", "labels"}


async def test_candidates_stop_at_the_page_cap_with_a_warning(
    site: JiraSite, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for number in range(1, 251):
        site.add(f"ABC-{number}", title=f"Open {number}")
    monkeypatch.setattr(jira_host, "_SEARCH_PAGES", 2)

    with caplog.at_level(logging.WARNING, logger=jira_host.__name__):
        found = await _tracker().candidates("ABC")

    assert len(found) == 200
    assert "ABC" in caplog.text


async def test_a_listing_ref_that_is_no_project_key_is_refused(site: JiraSite) -> None:
    with pytest.raises(ValueError):
        await _tracker().candidates('ABC" OR project = "XYZ')

    assert site.calls == []


async def test_check_states(site: JiraSite) -> None:
    ok = await _tracker().check("ABC")
    calls = list(site.calls)
    missing = await _tracker().check("XYZ")
    no_type = await _tracker(issue_type="Story").check("ABC")
    subtask = await _tracker(issue_type="sub-task").check("ABC")
    site.permissions.discard("ASSIGN_ISSUES")
    no_assign = await _tracker().check("ABC")

    assert ok == TrackerCheck("ok", "project ABC is reachable")
    assert calls == [
        ("GET", "/rest/api/2/project/ABC"),
        ("GET", "/rest/api/2/mypermissions"),
        ("GET", "/rest/api/2/myself"),
    ]
    assert missing == TrackerCheck(
        "blocked", "the Jira site has no project XYZ, or the token's user cannot browse it"
    )
    assert no_type == TrackerCheck("warn", "no issue type named Story in ABC")
    assert subtask == TrackerCheck("warn", "no issue type named sub-task in ABC")
    assert no_assign == TrackerCheck("warn", "the token's user lacks ASSIGN_ISSUES in ABC")


async def test_check_warns_when_the_token_belongs_to_another_user(site: JiraSite) -> None:
    site.me = "bob"

    rotated = await _tracker().check("ABC")
    site.permissions.discard("ADD_COMMENTS")
    both = await _tracker().check("ABC")

    assert rotated == TrackerCheck(
        "warn", "the token belongs to bob, not factorial-bot: save the Jira connection again"
    )
    assert both == TrackerCheck(
        "warn",
        "the token's user lacks ADD_COMMENTS in ABC; the token belongs to bob, not "
        "factorial-bot: save the Jira connection again",
    )


async def test_a_revoked_token_blocks_and_never_quotes_jira(site: JiraSite) -> None:
    site.add("ABC-1", title="Behind a revoked token")
    tracker = _tracker()
    site.revoke()

    verdict = await tracker.check("ABC")
    with pytest.raises(JiraError) as raised:
        await tracker.ticket("ABC", "ABC-1")

    assert verdict == TrackerCheck("blocked", _REVOKED)
    shown = f"{verdict.summary} {verdict.detail or ''} {raised.value}"
    assert raised.value.status == 401
    assert JIRA_TOKEN not in shown and "<html" not in shown.casefold()


async def test_a_check_jira_could_not_answer_raises(site: JiraSite) -> None:
    site.throttle(5)

    with pytest.raises(JiraError):
        await _tracker().check("ABC")


async def test_hold_until_follows_a_429(site: JiraSite) -> None:
    site.add("ABC-1", title="Busy")
    tracker = _tracker()
    site.throttle(30)

    with pytest.raises(JiraError):
        await tracker.ticket("ABC", "ABC-1")

    held = tracker.hold_until("ABC")
    assert held is not None
    expected = datetime.now(UTC) + timedelta(seconds=30)
    assert abs((held - expected).total_seconds()) < 5


async def test_people_lookup(site: JiraSite, sent: list[tuple[str, str, Any]]) -> None:
    for index in range(30):
        site.users[f"extra{index:02d}"] = f"Extra {index}"
    tracker = _tracker()

    found = await tracker.find_people("ABC", "alice")
    extras = await tracker.find_people("ABC", "extra")
    assignable = [
        await tracker.assignable("ABC", "alice"),
        await tracker.assignable("ABC", "ali"),
        await tracker.assignable("ABC", "ghost"),
        await tracker.assignable("XYZ", "alice"),
    ]

    assert found == [TrackerPerson("alice", "Alice Example")]
    assert len(extras) == 20
    assert assignable == [True, False, False, False]
    searched = [path for method, path, _ in sent if method == "GET"]
    assert set(searched) == {"/rest/api/2/user/assignable/search"}


async def test_names_are_read_one_user_at_a_time_and_an_unknown_one_is_skipped(
    site: JiraSite,
) -> None:
    for index in range(150):
        site.users[f"extra{index:03d}"] = f"Extra {index}"
    tracker = _tracker()

    named = await tracker.name_people("ABC", ["alice", "bob", "alice", "nobody"])
    asked = site.calls.count(("GET", "/rest/api/2/user"))
    site.calls.clear()
    many = await tracker.name_people("ABC", [f"extra{index:03d}" for index in range(150)])

    assert named == {"alice": "Alice Example", "bob": "Bob Example"}
    assert asked == 3
    assert len(many) == 100 and site.calls.count(("GET", "/rest/api/2/user")) == 100


async def test_labels_are_those_the_project_s_issues_carry(site: JiraSite) -> None:
    site.projects.add("XYZ")
    site.add("ABC-1", title="One", labels={"a", "b"})
    site.add("ABC-2", title="Two", labels={"b", "c"})
    site.add("ABC-3", title="None")
    site.add("XYZ-1", title="Elsewhere", labels={"other"})
    tracker = _tracker()

    labels = await tracker.labels("ABC")
    one_page = list(site.calls)
    for number in range(4, 704):
        site.add(f"ABC-{number}", title="Many", labels={f"label-{number}"})
    site.calls.clear()
    capped = await tracker.labels("ABC")

    every = {
        label for issue in site.issues.values() if issue.key[:4] == "ABC-" for label in issue.labels
    }
    assert labels == frozenset({"a", "b", "c"})
    assert one_page == [("POST", "/rest/api/2/search")]
    assert capped < every
    assert site.calls == [("POST", "/rest/api/2/search")] * 5


async def test_the_port_s_rules(site: JiraSite) -> None:
    tracker = _tracker()

    assert tracker.kind == "jira"
    assert tracker.bot_login == BOT
    assert tracker.keys is JIRA_KEYS
    assert tracker.closes_on_merge is False
    assert tracker.max_assignees == 1
    assert tracker.label_rule.refuses("factorial:new") is None
    assert tracker.label_rule.refuses("two words") is not None
    assert tracker.label_rule.refuses("x" * 256) is not None
    assert tracker.label_rule.defined_on_use
    assert tracker.withheld_secrets == frozenset({JIRA_ACCESS_TOKEN, JIRA_WEBHOOK_SECRET})
    assert tracker.is_delivery_author(BOT) and not tracker.is_delivery_author("alice")
    assert tracker.ticket_href("ABC", "ABC-1") == f"{JIRA_BASE}/browse/ABC-1"
    assert await tracker.listed_ticket("ABC", "ABC-1", [], None) is None
    assert tracker.hold_until("ABC") is None
    assert site.calls == []


async def test_a_ticket_link_keeps_the_context_path() -> None:
    tracker = _tracker(base="https://acme.example/jira")

    assert tracker.ticket_href("ABC", "ABC-1") == "https://acme.example/jira/browse/ABC-1"


async def test_creating_a_label_writes_nothing(site: JiraSite) -> None:
    await _tracker().create_label("ABC", "factorial:spec", "0e8a16", "Spec in review")

    assert site.calls == []


async def test_labels_replace_the_set(site: JiraSite, sent: list[tuple[str, str, Any]]) -> None:
    site.add("ABC-1", title="Labelled", labels={"old", "factorial:new"})

    await _tracker().writes("ABC").set_labels("ABC-1", ["keep", "factorial:spec", "keep"])

    assert site.issues["ABC-1"].labels == ["factorial:spec", "keep"]
    assert sent == [
        ("PUT", "/rest/api/2/issue/ABC-1", {"fields": {"labels": ["factorial:spec", "keep"]}})
    ]


async def test_a_label_with_a_space_is_refused_before_the_call(site: JiraSite) -> None:
    site.add("ABC-1", title="Labelled")

    with pytest.raises(JiraError) as raised:
        await _tracker().writes("ABC").set_labels("ABC-1", ["factorial:new", "two words"])

    assert raised.value.status == 400
    assert "'two words'" in raised.value.reason
    assert site.calls == []


async def test_the_first_assignee_is_written_and_an_empty_list_unassigns(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    site.add("ABC-1", title="Assigned", assignee="alice")
    writes = _tracker().writes("ABC")

    await writes.set_assignees("ABC-1", ["bob", "alice"])
    second = site.issues["ABC-1"].assignee
    await writes.set_assignees("ABC-1", [])

    assert second == "bob"
    assert site.issues["ABC-1"].assignee is None
    assert sent == [
        ("PUT", "/rest/api/2/issue/ABC-1/assignee", {"name": "bob"}),
        ("PUT", "/rest/api/2/issue/ABC-1/assignee", {"name": None}),
    ]


async def test_a_comment_is_wiki_and_internal(site: JiraSite) -> None:
    site.add("ABC-1", title="Talked about")
    body = "**Spec ready.**\nSee [the pull request](https://x.test/pr/1)."
    tracker = _tracker()

    await tracker.writes("ABC").comment("ABC-1", body)
    read = await tracker.ticket_comments("ABC", "ABC-1")

    stored = site.comments["ABC-1"][-1]
    assert stored["body"] == markdown_to_wiki(body)
    assert stored["properties"] == [{"key": "sd.public.comment", "value": {"internal": True}}]
    assert (read[-1].author, read[-1].body) == (BOT, normalized(body))


async def test_a_comment_by_another_user_is_not_factorial_s(site: JiraSite) -> None:
    site.users["bob"] = "Factorial"
    site.add("ABC-1", title="Talked about")
    site.comment("ABC-1", "Done.", author="bob")
    site.comment("ABC-1", "Ready.", author=BOT)
    site.me = "bob"
    tracker = _tracker()
    view = tracker.observe("ABC", "ABC-1")

    comments = await view.issue_comments()

    assert [comment.author for comment in comments] == ["bob", BOT]
    assert [view.is_delivery_author(comment.author) for comment in comments] == [False, True]
    assert not tracker.is_delivery_author("bob")


async def test_inert_comment_is_what_jira_shows() -> None:
    body = "/close\n[~alice] @alice\n- item"

    assert _tracker().inert_comment(body) == normalized(body)


async def test_close_takes_a_done_transition_and_fills_resolution(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    site.add("ABC-1", title="Finished")

    await _tracker().writes("ABC").close("ABC-1")

    issue = site.issues["ABC-1"]
    assert (issue.category, issue.resolution) == ("done", "Done")
    assert sent[-1] == (
        "POST",
        "/rest/api/2/issue/ABC-1/transitions",
        {"transition": {"id": "31"}, "fields": {"resolution": {"name": "Done"}}},
    )


async def test_close_prefers_the_named_transition(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    site.add("ABC-1", title="Rejected")
    site.transitions["To Do"] = [_START, *site.transitions["To Do"][1:], _done("51", "Reject")]

    await _tracker(close_transition="reject").writes("ABC").close("ABC-1")

    assert sent[-1][2] == {"transition": {"id": "51"}}
    assert site.issues["ABC-1"].category == "done"


async def test_close_refuses_when_no_done_transition_is_available(site: JiraSite) -> None:
    site.add("ABC-1", title="Stuck")
    site.transitions["To Do"] = [_START]

    with pytest.raises(JiraError) as raised:
        await _tracker(close_transition="Ship").writes("ABC").close("ABC-1")

    assert raised.value.status == 409
    assert "To Do" in raised.value.reason
    assert "close_transition" in raised.value.reason and "Ship" in raised.value.reason


async def test_close_skips_a_done_transition_that_needs_other_fields(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    site.add("ABC-1", title="Needs more")
    needs = {"customfield_10050": {"required": True, "name": "Root cause"}}
    site.transitions["To Do"] = [_START, _done("61", "Finish", needs)]

    with pytest.raises(JiraError) as raised:
        await _tracker().writes("ABC").close("ABC-1")

    assert raised.value.status == 409
    assert not [call for call in sent if call[0] == "POST"]


async def test_closing_a_done_issue_writes_nothing(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    site.add("ABC-1", title="Closed by a person", status_category="done")

    await _tracker().writes("ABC").close("ABC-1")

    assert not [call for call in sent if call[0] == "POST"]
    assert site.issues["ABC-1"].status == "Done"


async def test_writes_to_a_key_outside_the_source_make_no_call(site: JiraSite) -> None:
    site.projects.add("XYZ")
    site.add("XYZ-1", title="Elsewhere")
    writes = _tracker().writes("ABC")

    for key in ("XYZ-1", "abc-1"):
        with pytest.raises(ValueError):
            await writes.set_labels(key, ["factorial:new"])
        with pytest.raises(ValueError):
            await writes.set_assignees(key, ["alice"])
        with pytest.raises(ValueError):
            await writes.comment(key, "hello")
        with pytest.raises(ValueError):
            await writes.close(key)

    assert site.calls == []


async def test_writes_to_a_moved_key_are_refused(site: JiraSite) -> None:
    site.projects.add("XYZ")
    site.add("ABC-12", title="Moved")
    site.move("ABC-12", "XYZ-3")
    writes = _tracker().writes("ABC")

    with pytest.raises(ValueError):
        await writes.set_labels("XYZ-3", ["factorial:new"])
    with pytest.raises(ValueError):
        await writes.comment("XYZ-3", "hello")

    assert site.calls == []


async def test_every_write_to_a_missing_issue_is_404(site: JiraSite) -> None:
    writes = _tracker().writes("ABC")
    attempts = [
        writes.set_labels("ABC-9", ["factorial:new"]),
        writes.set_assignees("ABC-9", ["alice"]),
        writes.comment("ABC-9", "hello"),
        writes.close("ABC-9"),
    ]

    for attempt in attempts:
        with pytest.raises(JiraError) as raised:
            await attempt
        assert raised.value.status == 404


_MARKER = "factorial-request:1:0123456789abcdef"


def _marked(site: JiraSite, key: str, at: datetime, *, creator: str = BOT) -> None:
    site.add(
        key,
        title=key,
        body=wiki_text("Asked.", marker_line(_MARKER)),
        creator=creator,
        created=at,
    )


async def test_creation_reads_back_what_a_read_gives(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    tracker = _tracker(issue_type="task")

    created = await tracker.create_ticket(
        "ABC",
        title="Sign in",
        body="Let people **sign in**.",
        labels=["factorial:new"],
        assignees=["alice", "bob"],
    )
    again = await tracker.create_ticket("ABC", title="Two", body="", labels=[], assignees=[])

    assert created == await tracker.ticket("ABC", created.key)
    assert (created.key, again.key) == ("ABC-1", "ABC-2")
    assert created.assignees == ("alice",) and again.assignees == ()
    assert site.issues["ABC-1"].description == markdown_to_wiki("Let people **sign in**.")
    creates = ("POST", "/rest/api/2/issue")
    posted = [body for method, path, body in sent if (method, path) == creates]
    assert posted[0]["fields"]["issuetype"] == {"id": "10001"}
    assert posted[0]["fields"]["project"] == {"key": "ABC"}
    assert posted[0]["fields"]["assignee"] == {"name": "alice"}
    assert "assignee" not in posted[1]["fields"]
    asked = [path for _, path, _ in sent if path == "/rest/api/2/project/ABC"]
    assert asked == ["/rest/api/2/project/ABC"]


async def test_creation_with_an_unknown_issue_type_is_refused(site: JiraSite) -> None:
    refusals: list[JiraError] = []
    for issue_type in ("Story", "Sub-task"):
        with pytest.raises(JiraError) as raised:
            await _tracker(issue_type=issue_type).create_ticket(
                "ABC", title="New", body="", labels=[], assignees=[]
            )
        refusals.append(raised.value)

    assert [(error.status, error.reason) for error in refusals] == [
        (422, "no issue type named Story in ABC"),
        (422, "no issue type named Sub-task in ABC"),
    ]
    assert ("POST", "/rest/api/2/issue") not in site.calls


async def test_find_marked_takes_the_first_since_the_create_began(site: JiraSite) -> None:
    _marked(site, "ABC-1", _SEEDED + timedelta(seconds=5))
    _marked(site, "ABC-2", _SEEDED + timedelta(seconds=20))
    _marked(site, "ABC-3", _SEEDED + timedelta(seconds=40))
    site.add("ABC-4", title="Unmarked", creator=BOT, created=_SEEDED + timedelta(seconds=15))
    site.add(
        "ABC-5",
        title="Marker not last",
        body=wiki_text("Asked.", marker_line(_MARKER), "Then edited."),
        creator=BOT,
        created=_SEEDED + timedelta(seconds=12),
    )

    found = await _tracker().find_marked(
        "ABC", _MARKER, creator=BOT, since=_SEEDED + timedelta(seconds=10)
    )

    assert found is not None and found.key == "ABC-2"


async def test_find_marked_ignores_another_creator(site: JiraSite) -> None:
    _marked(site, "ABC-1", _SEEDED + timedelta(seconds=20), creator="alice")

    found = await _tracker().find_marked("ABC", _MARKER, creator=BOT, since=_SEEDED)

    assert found is None


async def test_the_marker_search_reaches_a_day_back_and_compares_exactly(
    site: JiraSite, sent: list[tuple[str, str, Any]]
) -> None:
    since = datetime(2026, 1, 1, 0, 0, 30, 250_000, tzinfo=UTC)
    _marked(site, "ABC-1", since - timedelta(seconds=1))
    _marked(site, "ABC-2", since + timedelta(seconds=1))

    found = await _tracker().find_marked("ABC", _MARKER, creator=BOT, since=since)

    assert found is not None and found.key == "ABC-2"
    assert sent[0][2] == {
        "jql": f'project = "ABC" AND creator = "{BOT}" AND created >= "2025-12-31" '
        "ORDER BY created ASC, key ASC",
        "fields": sent[0][2]["fields"],
        "startAt": 0,
        "maxResults": 100,
    }


async def test_find_marked_unconfirmed_past_five_pages(site: JiraSite) -> None:
    for number in range(1, 501):
        site.add(f"ABC-{number}", title="Unmarked", creator=BOT, created=_SEEDED)
    tracker = _tracker()

    exactly_five = await tracker.find_marked("ABC", _MARKER, creator=BOT, since=_SEEDED)
    site.add("ABC-501", title="Unmarked", creator=BOT, created=_SEEDED)
    with pytest.raises(MarkerUnconfirmed):
        await tracker.find_marked("ABC", _MARKER, creator=BOT, since=_SEEDED)

    assert exactly_five is None


async def test_a_creator_that_is_not_a_username_is_refused_before_any_call(
    site: JiraSite,
) -> None:
    for creator in ('x" OR project = OTHER', "a\\b", ""):
        with pytest.raises(ValueError):
            await _tracker().find_marked("ABC", _MARKER, creator=creator, since=_SEEDED)

    assert site.calls == []
