"""A transferred issue's old address answers with a redirect to another repository's issue, and
`GitHubTracker.ticket` must not read that issue as the one asked for."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from orchestrator.adapters.state import IssueState, StateSource
from orchestrator.github.contents import RepoContents
from orchestrator.github.host import GitHubTracker
from orchestrator.worker.context import ProjectGitHub
from tests.tracker_fakes import (  # pyright: ignore[reportPrivateUsage]
    GitHubIssuesApi,
    IssueBook,
    _github_issue,
)

_OLD = "/repos/acme/app/issues/12"
_NEW = "/repositories/9/issues/12"


def _tracker(
    handler: Callable[[httpx.Request], httpx.Response], book: IssueBook
) -> GitHubTracker:
    client = GitHubIssuesApi(book).client()
    client._transport = httpx.MockTransport(handler)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    return GitHubTracker(ProjectGitHub.over(client, RepoContents(client), bot_login=book.actor))


def _book() -> IssueBook:
    book = IssueBook()
    book.add("Mine", key="12")
    book.add("Other", key="13")
    return book


def _moved(book: IssueBook, sent: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    """Issue 12 moved to another repository, where it is issue 12 again."""
    api = GitHubIssuesApi(book)
    elsewhere = IssueBook(repo="other/place")
    elsewhere.add("Not mine", key="12")

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        if request.url.path == _OLD:
            return httpx.Response(301, headers={"location": f"https://api.github.com{_NEW}"})
        if request.url.path == _NEW:
            return httpx.Response(200, json=_github_issue(elsewhere, "12"))
        return api(request)

    return handle


async def test_a_transferred_issue_reads_as_none() -> None:
    book = _book()
    tracker = _tracker(_moved(book, []), book)
    assert await tracker.ticket(book.repo, "12") is None


async def test_an_answer_from_the_same_repository_in_other_letter_case_still_reads() -> None:
    book = _book()
    api = GitHubIssuesApi(book)

    def handle(request: httpx.Request) -> httpx.Response:
        response = api(request)
        if request.url.path == _OLD:
            body = json.loads(response.content)
            body["repository_url"] = "https://api.github.com/repos/ACME/App"
            return httpx.Response(200, json=body)
        return response

    issue = await _tracker(handle, book).ticket(book.repo, "12")
    assert issue is not None and issue.title == "Mine"


async def test_an_enterprise_server_answer_reads_as_the_ticket() -> None:
    book = _book()
    api = GitHubIssuesApi(book)

    def handle(request: httpx.Request) -> httpx.Response:
        response = api(request)
        if request.url.path == _OLD:
            body = json.loads(response.content)
            body["repository_url"] = "https://ghe.example.com/api/v3/repos/acme/app"
            return httpx.Response(200, json=body)
        return response

    issue = await _tracker(handle, book).ticket(book.repo, "12")
    assert issue is not None and issue.key == "12"


async def test_a_state_source_that_cannot_say_where_its_issue_is_never_passes_one() -> None:
    """Whatever the source answers for issue 12, a source with no `issue_home` cannot show it is
    still in the repository asked, so the read fails rather than pass a moved issue as 12."""
    book = _book()
    elsewhere = IssueState(
        key="12", title="Not mine", body="", state="open", labels=frozenset(), assignees=()
    )

    async def issue() -> IssueState:
        return elsewhere

    def unhomed(_repo: str, _key: str | None) -> StateSource:
        return SimpleNamespace(issue=issue)  # type: ignore[return-value]

    client = GitHubIssuesApi(book).client()
    github = ProjectGitHub.over(client, RepoContents(client), bot_login=book.actor)
    tracker = GitHubTracker(replace(github, state_source=unhomed))
    with pytest.raises(TypeError):
        await tracker.ticket(book.repo, "12")
