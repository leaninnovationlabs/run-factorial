"""The reference tracker keys its tickets by text, names its own users and signs its own webhook,
and shares nothing with a code host; the HTTP fakes serve GitHub's and GitLab's APIs over one
in-memory book, so the shipped trackers run their real clients against it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import marker_line
from orchestrator.adapters.keys import NUMERIC_KEYS, PrReference
from orchestrator.adapters.merges import MergeRefused
from orchestrator.adapters.registry import (
    HostFailure,
    host_failure,
    host_registries,
    is_code_host,
    key_grammar,
    registered_trackers,
    tracker_entry,
)
from orchestrator.adapters.state import IssueState, Mergeability
from orchestrator.adapters.webhooks import TrackerWake
from orchestrator.db.models import Project
from orchestrator.forge.contents import TreeEntry
from orchestrator.github.contents import RepoContents
from orchestrator.github.host import GitHubTracker
from orchestrator.gitlab.client import GitLabError
from orchestrator.gitlab.host import GitLabForge, GitLabTracker
from orchestrator.worker.context import ProjectGitHub
from tests.reconcile_world import FakeGitHub
from tests.reference_tracker import (
    REFERENCE_KIND,
    SIGNATURE_HEADER,
    ReferenceFailure,
    ReferenceTracker,
    ReferenceWebhook,
    normalize_ref,
    reference_entry,
    sign,
)
from tests.tracker_entries import registered
from tests.tracker_fakes import GitHubIssuesApi, GitLabApi, IssueBook, gitlab_client


@pytest.fixture
def reference() -> Iterator[ReferenceTracker]:
    """A reference tracker registered for one test, and gone after it."""
    tracker = ReferenceTracker()
    with registered(reference_entry(tracker)):
        yield tracker


def test_the_reference_tracker_shares_nothing_with_a_code_host() -> None:
    tracker = ReferenceTracker()
    entry = reference_entry(tracker)
    assert not entry.code_host and entry.keys.parse("REF-12") == "REF-12"
    assert entry.keys.parse("12") is None and NUMERIC_KEYS.parse("REF-12") is None
    assert tracker.bot_login == "ref-bot" and not tracker.closes_on_merge
    assert entry.display is not None
    assert entry.display("REF", None).ticket_href("REF-12") == "https://tracker.example/browse/REF-12"
    assert entry.normalize_ref(" REF ") == "REF"
    with pytest.raises(ValueError):
        entry.normalize_ref("acme/app")


@pytest.mark.parametrize(
    "text",
    [
        "#REF-12",
        "ref-12",
        "REF-0",
        "12",
        "REF-012",
        "R-12",
        "REF12",
        "REF-12 ",
        "REF-12\n",
        "REF-1234567890123",
        "ABCDEFGHIJK-1",
    ],
)
def test_reference_keys_refuse_every_other_spelling(text: str) -> None:
    assert reference_entry(ReferenceTracker()).keys.parse(text) is None


def test_a_reference_key_is_read_from_a_branch_and_named_without_closing() -> None:
    keys = reference_entry(ReferenceTracker()).keys
    assert keys.in_branch("spec/REF-12-add-login") == "REF-12"
    assert keys.in_branch("spec/REF-12") == "REF-12"
    assert keys.in_branch("spec/12-add-login") is None
    assert keys.in_branch("spec/REF-012-add-login") is None
    assert NUMERIC_KEYS.in_branch("spec/REF-12-add-login") is None
    assert keys.display("REF-12") == "REF-12"
    assert keys.pr_reference("REF-12") == PrReference("[REF-12]", None)


@pytest.mark.parametrize("ref", ["", "   ", "acme/app", "ref", "R", "REF-12", "ABCDEFGHIJK"])
def test_a_ticket_source_names_one_project_key(ref: str) -> None:
    with pytest.raises(ValueError, match="is not a project key"):
        normalize_ref(ref)


async def test_the_reference_tracker_reads_and_writes_its_own_tickets() -> None:
    tracker = ReferenceTracker()
    tracker.add("REF-12", title="Add login", labels={"factorial:new"}, assignees=("acc-1",))
    tracker.add_comment("REF-12", "first")
    view = tracker.observe("REF", "REF-12")
    assert (await view.issue()).labels == {"factorial:new"}

    writes = tracker.writes("REF")
    await writes.set_labels("REF-12", ["factorial:plan", "bug"])
    # A code-host login is no user of this tracker, so it never lands.
    await writes.set_assignees("REF-12", ["acc-2", "operator"])
    await writes.comment("REF-12", "hello")
    await writes.close("REF-12")

    assert (await view.issue()).labels == {"factorial:new"}, "a view is one tick's read"
    assert await tracker.ticket("REF", "REF-12") == IssueState(
        key="REF-12",
        title="Add login",
        body="",
        state="closed",
        labels=frozenset({"factorial:plan", "bug"}),
        assignees=("acc-2",),
    )
    comments = await tracker.ticket_comments("REF", "REF-12")
    assert [(c.author, c.body) for c in comments] == [("acc-1", "first"), ("ref-bot", "hello")]
    assert tracker.writes_log == [
        ("set_labels", "REF-12"),
        ("set_assignees", "REF-12"),
        ("comment", "REF-12"),
        ("close", "REF-12"),
    ]
    assert tracker.is_delivery_author("ref-bot") and not tracker.is_delivery_author("acc-1")
    assert await tracker.candidates("REF") == ()


async def test_the_reference_tracker_refuses_what_it_cannot_hold() -> None:
    tracker = ReferenceTracker()
    tracker.add("REF-12")
    assert await tracker.ticket("REF", "REF-99") is None
    for key in ("12", "#REF-12", "ABC-3"):
        with pytest.raises(ValueError, match="is not a ticket key of REF"):
            tracker.observe("REF", key)
    with pytest.raises(ReferenceFailure) as missing:
        await tracker.ticket("ABC", "ABC-3")
    assert missing.value.status == 404
    with pytest.raises(ReferenceFailure) as unwritten:
        await tracker.writes("REF").close("REF-99")
    assert unwritten.value.status == 404
    with pytest.raises(ReferenceFailure) as spaced:
        await tracker.writes("REF").set_labels("REF-12", ["needs review"])
    assert (spaced.value.status, tracker.writes_log) == (400, [])
    assert (await tracker.check("REF")).state == "ok"
    assert (await tracker.check("ABC")).state == "blocked"


async def test_a_created_ticket_is_found_by_its_marker() -> None:
    """The bot's earliest marked ticket since the create began: not an older one, and not a
    person's copy of the marker, whatever its number."""
    marked = f"text\n{marker_line('m-1')}"
    tracker = ReferenceTracker()
    tracker.add("REF-8", body=marked, author="ref-bot")
    tracker.add("REF-9")
    since = datetime.now(UTC)
    tracker.add("REF-10", body=marked, at=datetime.now(UTC))

    created = await tracker.create_ticket(
        "REF", title="New", body=marked, labels=["factorial:new"], assignees=["acc-1", "alice"]
    )

    assert (created.key, created.assignees) == ("REF-11", ("acc-1",))
    assert await tracker.find_marked("REF", "m-1", creator="ref-bot", since=since) == created
    copy = await tracker.find_marked("REF", "m-1", creator="acc-1", since=since)
    assert copy is not None and copy.key == "REF-10"
    ever = datetime.min.replace(tzinfo=UTC)
    older = await tracker.find_marked("REF", "m-1", creator="ref-bot", since=ever)
    assert older is not None and older.key == "REF-8"
    assert await tracker.find_marked("REF", "m-2", creator="ref-bot", since=since) is None
    assert [t.key for t in await tracker.candidates("REF")] == [
        "REF-8",
        "REF-9",
        "REF-10",
        "REF-11",
    ]
    assert await tracker.assignable("REF", "acc-1")
    assert not await tracker.assignable("REF", "alice")
    await tracker.create_label("REF", "factorial:plan", "1d76db", "Plan")
    assert await tracker.labels("REF") == {"factorial:new", "factorial:plan"}


def test_the_reference_webhook_reads_a_signed_delivery() -> None:
    webhook = ReferenceWebhook()
    body = json.dumps({"key": "REF-12", "action": "updated", "title": "prose"}).encode()

    assert webhook.verify({SIGNATURE_HEADER: sign("s3", body)}, body, "s3")
    assert webhook.read({}, body) == TrackerWake(
        key="REF-12", may_admit=True, facts={"action": "updated"}
    )


@pytest.mark.parametrize(
    ("headers", "secret"),
    [
        ({}, "s3"),
        ({SIGNATURE_HEADER: sign("guess", b"{}")}, "s3"),
        ({SIGNATURE_HEADER: sign("s3", b"another body")}, "s3"),
        ({SIGNATURE_HEADER: "sha256=café"}, "s3"),
        ({SIGNATURE_HEADER: "\udcff"}, "s3"),
        ({SIGNATURE_HEADER: sign("", b"{}")}, ""),
    ],
    ids=["unsigned", "wrong-secret", "another-body", "not-ascii", "surrogate", "no-secret"],
)
def test_the_reference_webhook_refuses_without_raising(
    headers: dict[str, str], secret: str
) -> None:
    assert ReferenceWebhook().verify(headers, b"{}", secret) is False


@pytest.mark.parametrize(
    ("body", "key"),
    [
        (b"not json", None),
        (b"\xff\xfe", None),
        (b"[" * 100_000, None),
        (b'["REF-12"]', None),
        (b'{"key": 12, "action": ["created"]}', None),
        (b'{"key": "REF-12", "action": "renamed"}', "REF-12"),
    ],
    ids=["text", "not-utf8", "deep", "list", "wrong-types", "unknown-action"],
)
def test_a_delivery_it_cannot_read_asks_nothing(body: bytes, key: str | None) -> None:
    assert ReferenceWebhook().read({}, body) == TrackerWake(key=key, may_admit=False, facts={})


def test_nothing_registers_the_reference_tracker_at_import() -> None:
    assert REFERENCE_KIND not in registered_trackers()


def test_the_reference_tracker_registers_its_own_entry(reference: ReferenceTracker) -> None:
    entry = tracker_entry(REFERENCE_KIND)
    assert entry.webhook is not None and not is_code_host(REFERENCE_KIND)
    assert entry.credentials == reference.withheld_secrets
    assert entry.credentials == {"REFERENCE_TOKEN", "REFERENCE_WEBHOOK_SECRET"}
    assert entry.webhook_credential == "REFERENCE_WEBHOOK_SECRET"
    assert entry.labels is reference.label_rule
    assert key_grammar(REFERENCE_KIND).parse("REF-12") == "REF-12"
    assert host_failure(ReferenceFailure(400, "no spaces")) == HostFailure(400)


async def test_its_connection_is_the_tracker_while_connected(reference: ReferenceTracker) -> None:
    async def no_github(session: AsyncSession, project: Project) -> None:
        del session, project

    project = Project(name="p", github_repo="acme/app")
    session = cast("AsyncSession", None)
    trackers, _ = host_registries(no_github)
    assert await trackers[REFERENCE_KIND](session, project) is reference

    reference.connected = False
    trackers, _ = host_registries(no_github)
    assert await trackers[REFERENCE_KIND](session, project) is None


def _seeded(repo: str) -> IssueBook:
    book = IssueBook(repo=repo, members={"alice": 7})
    book.add("Add login", key="12", labels={"factorial:new"})
    book.comment("12", "first")
    return book


async def test_the_github_tracker_reads_and_writes_through_the_issue_fake() -> None:
    book = _seeded("acme/app")
    api = GitHubIssuesApi(book)
    client = api.client()
    tracker = GitHubTracker(ProjectGitHub.over(client, RepoContents(client), bot_login=book.actor))

    view = tracker.observe("acme/app", "12")
    assert (await view.issue()).labels == {"factorial:new"}
    assert [c.body for c in await view.issue_comments()] == ["first"]
    writes = tracker.writes("acme/app")
    await writes.set_labels("12", ["factorial:plan", "bug"])
    await writes.set_assignees("12", ["alice", "mallory"])
    await writes.comment("12", "hello")
    await writes.close("12")

    assert await tracker.ticket("acme/app", "12") == IssueState(
        key="12",
        title="Add login",
        body="",
        state="closed",
        labels=frozenset({"factorial:plan", "bug"}),
        assignees=("alice",),
    )
    assert (book.comments["12"][-1].author, book.comments["12"][-1].body) == (
        "factory-bot",
        "hello",
    )
    assert await tracker.ticket("acme/app", "99") is None
    assert await tracker.ticket("other/app", "12") is None
    assert ("GET", "/repos/other/app/issues/12") in api.requests

    since = datetime.now(UTC)
    created = await tracker.create_ticket(
        "acme/app",
        title="New",
        body=f"x\n{marker_line('m-1')}",
        labels=["factorial:new"],
        assignees=["alice"],
    )
    found = await tracker.find_marked("acme/app", "m-1", creator=book.actor, since=since)
    assert (created.key, found) == ("13", created)
    assert [t.key for t in await tracker.candidates("acme/app")] == ["13"]
    assert await tracker.labels("acme/app") == {"factorial:new", "factorial:plan", "bug"}
    assert await tracker.assignable("acme/app", "alice")
    assert not await tracker.assignable("acme/app", "mallory")


async def test_the_gitlab_tracker_reads_and_writes_through_the_issue_fake() -> None:
    book = _seeded("grp/app")
    tracker = GitLabTracker(gitlab_client(book))

    view = tracker.observe("grp/app", "12")
    assert (await view.issue()).labels == {"factorial:new"}
    assert [c.body for c in await view.issue_comments()] == ["first"]
    writes = tracker.writes("grp/app")
    await writes.set_labels("12", ["factorial:plan", "bug"])
    await writes.set_assignees("12", ["alice"])
    await writes.comment("12", "hello")
    await writes.close("12")
    with pytest.raises(GitLabError, match="not a project member"):
        await writes.set_assignees("12", ["mallory"])

    assert await tracker.ticket("grp/app", "12") == IssueState(
        key="12",
        title="Add login",
        body="",
        state="closed",
        labels=frozenset({"factorial:plan", "bug"}),
        assignees=("alice",),
    )
    assert await tracker.ticket("grp/app", "99") is None
    assert await tracker.ticket("grp/other", "12") is None

    since = datetime.now(UTC)
    created = await tracker.create_ticket(
        "grp/app",
        title="New",
        body=f"x\n{marker_line('m-1')}",
        labels=["factorial:new"],
        assignees=["alice"],
    )
    found = await tracker.find_marked("grp/app", "m-1", creator=book.actor, since=since)
    assert (created.key, created.assignees, found) == ("13", ("alice",), created)
    assert [t.key for t in await tracker.candidates("grp/app")] == ["13"]
    await tracker.create_label("grp/app", "factorial:plan", "1d76db", "Plan")
    assert await tracker.labels("grp/app") == {"factorial:new", "factorial:plan", "bug"}
    assert await tracker.assignable("grp/app", "alice")
    assert not await tracker.assignable("grp/app", "mallory")
    assert tracker.ticket_href("grp/app", "12") == "https://gitlab.test/grp/app/-/issues/12"


async def test_the_gitlab_forge_reads_and_merges_a_fake_github_s_code() -> None:
    code = FakeGitHub(repo="grp/app", issue=IssueState("12", "", "", "open", frozenset(), ()))
    code.deliver_spec(12)
    code.mark_ci_green("sha-1")
    code.approve("alice", "ship it")
    code.add_pr_comment(101, "alice", "looks good")
    code.permissions["alice"] = "write"
    code.trees["sha-1"] = (TreeEntry(path="docs/spec.md", sha="b1", size=10),)
    api = GitLabApi(
        IssueBook(repo="grp/issues"),
        code=code,
        code_repo="grp/app",
        file_texts={"spec/12-widget": {"docs/spec.md": "# Spec\n"}},
    )
    forge = GitLabForge(api.client())

    view = forge.observe("grp/app")
    assert [(b.name, b.sha) for b in await view.branches()] == [("spec/12-widget", "sha-1")]
    [pull] = await view.pull_requests()
    assert (pull.number, pull.head_ref, pull.state, pull.merged) == (
        101,
        "spec/12-widget",
        "open",
        False,
    )
    assert [run.conclusion for run in await view.check_runs("sha-1")] == ["success"]
    assert (await view.pr_review_verdict(101)).approvals_at("sha-1") == ("alice",)
    assert [r.body for r in await view.pr_reviews(101)] == ["ship it"]
    assert [c.body for c in await view.pr_comments(101)] == ["looks good"]
    assert await view.pr_mergeability(101) is Mergeability.CLEAN
    assert await view.repo_permission("alice") == "write"
    assert await view.files("spec/12-widget") == ("docs/spec.md",)
    assert await view.file_text("spec/12-widget", "docs/spec.md") == "# Spec\n"
    assert [entry.path for entry in await forge.trees("grp/app", "sha-1")] == ["docs/spec.md"]

    writes = forge.writes("grp/app")
    await writes.comment_pr(101, "merging")
    assert await writes.merge_pr(101, sha="sha-1") == "merged-sha-1"
    assert api.merges == [(101, "sha-1")]
    assert (code.pulls[0].merged, code.pr_comments[101][-1].body) == (True, "merging")
    assert await forge.observe("grp/app").pr_merged_by(101) == "factory-bot"
    with pytest.raises(MergeRefused):
        await writes.merge_pr(101, sha="sha-1")
    assert not any("/grp%2Fapp/issues" in path for _, path in api.requests)


async def test_the_gitlab_fake_refuses_to_merge_a_merge_request_in_conflict() -> None:
    """As GitLab does: a gate that merges on GitLab meets the refusal a conflict brings."""
    code = FakeGitHub(repo="grp/app", issue=IssueState("12", "", "", "open", frozenset(), ()))
    code.deliver_spec("12")
    code.mergeability = Mergeability.CONFLICTING
    api = GitLabApi(IssueBook(repo="grp/issues"), code=code, code_repo="grp/app")

    with pytest.raises(MergeRefused) as refused:
        await GitLabForge(api.client()).writes("grp/app").merge_pr(101, sha="sha-1")

    assert refused.value.status == 405
    assert (api.merges, code.pulls[0].merged) == ([], False)
