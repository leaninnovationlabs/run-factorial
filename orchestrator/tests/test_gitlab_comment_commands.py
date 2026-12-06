"""A run's comment on a GitLab ticket runs no quick action.

GitLab runs a line of a note that begins with `/` as a quick action (`/label`, `/close`,
`/assign`, `/move`), as the note's author. A comment posted as Factorial's GitLab account in
the tracker's inert form (`inert_comment`) has a zero-width space before each such line's slash:
it reads the same and runs nothing."""

from __future__ import annotations

import re
from typing import Any, cast

import pytest

from orchestrator.gitlab.host import GitLabTracker
from tests.tracker_fakes import GitLabApi, IssueBook

ZERO_WIDTH_SPACE = "\u200b"
#: Six lines that begin with a slash: four outside a code fence, with and without white space
#: before the slash, and two inside one. A slash later in a line is no command.
NOTE = (
    "## Verdict\n"
    "\n"
    "/label ~x\n"
    "  /close\n"
    "\t/assign @alice\n"
    "see /docs/setup.md for the steps\n"
    "/move other/place\n"
    "```\n"
    "/keep\n"
    "/unlabel ~triage\n"
    "```\n"
)


def _issue() -> tuple[GitLabApi, GitLabTracker]:
    book = IssueBook(repo="group/app")
    book.members.update(alice=7, bob=8)
    book.add("Add login", key="12", labels={"triage"}, assignees=["bob"])
    api = GitLabApi(book)
    return api, GitLabTracker(api.client())


def _commands(note: str) -> list[str]:
    return [line for line in note.split("\n") if re.match(r"\s*/", line)]


async def test_an_inert_note_has_no_line_gitlab_runs() -> None:
    api, tracker = _issue()

    await tracker.writes("group/app").comment("12", tracker.inert_comment(NOTE))

    (sent,) = api.notes_sent
    assert _commands(sent) == []
    assert sent.replace(ZERO_WIDTH_SPACE, "") == NOTE
    # The marker a postcondition or the delivery check matches is posted as written.
    assert sent.split("\n")[0] == "## Verdict"
    assert "\nsee /docs/setup.md for the steps\n" in sent
    issue = api.book.tickets["12"]
    assert (issue.labels, issue.assignees, issue.state) == ({"triage"}, ("bob",), "open")
    (stored,) = api.book.comments["12"]
    assert stored.body == sent


async def test_inside_a_code_fence_a_command_is_made_inert_too() -> None:
    """Which fences GitLab skips depends on the parser of its version: one reads only ```
    fences, one reads the Markdown. A line kept as written that GitLab reads would run."""
    api, tracker = _issue()

    await tracker.writes("group/app").comment("12", tracker.inert_comment("~~~\n/close\n~~~\n"))

    (sent,) = api.notes_sent
    assert sent == f"~~~\n{ZERO_WIDTH_SPACE}/close\n~~~\n"
    assert api.book.tickets["12"].state == "open"


@pytest.mark.parametrize(
    ("body", "inert"),
    [
        ("/close", "\u200b/close"),
        ("   /close", "   \u200b/close"),
        ("\t/close", "\t\u200b/close"),
        ("\r/close", "\r\u200b/close"),
        ("ok\r\n/close\r\n", "ok\r\n\u200b/close\r\n"),
        ("\n\n/close", "\n\n\u200b/close"),
        ("/", "\u200b/"),
        ("a /close", "a /close"),
        ("> /close", "> /close"),
        ("## Verdict\n\nok", "## Verdict\n\nok"),
    ],
)
def test_each_line_that_begins_with_a_slash_is_made_inert(body: str, inert: str) -> None:
    """GitLab drops a carriage return before it reads a line, so one before the slash still
    leaves a command; a slash later in a line, or after other text, is no command."""
    tracker = GitLabTracker(cast(Any, None))
    assert tracker.inert_comment(body) == inert
