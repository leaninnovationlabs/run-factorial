"""`GitHubProjector`: the issue writes take the ticket key as text and hand githubkit a number, a
pull request comment takes the issue-comment endpoint, and `merge_pr` tells a refusal the gate
waits on from an outage the tick fails on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from githubkit.exception import RequestFailed
from githubkit.response import Response

from orchestrator.github import GitHubProjector, MergeRefused


def _failed(status: int, body: Any) -> RequestFailed:
    request = httpx.Request("PUT", "https://api.github.com/repos/acme/widgets/pulls/7/merge")
    raw = httpx.Response(status, json=body, request=request)
    return RequestFailed(Response(raw, dict))


class _Client:
    def __init__(self, answer: Exception | str) -> None:
        self.answer = answer
        self.merges: list[dict[str, Any]] = []

    async def api(self, _repo: str) -> SimpleNamespace:
        return SimpleNamespace(rest=SimpleNamespace(pulls=SimpleNamespace(async_merge=self._merge)))

    async def _merge(self, owner: str, repo: str, number: int, **kwargs: Any) -> SimpleNamespace:
        self.merges.append(kwargs)
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(parsed_data=SimpleNamespace(sha=self.answer))


class _IssueClient:
    def __init__(self) -> None:
        self.numbers: list[object] = []

    async def api(self, _repo: str) -> SimpleNamespace:
        return SimpleNamespace(
            rest=SimpleNamespace(
                issues=SimpleNamespace(
                    async_set_labels=self._record,
                    async_update=self._record,
                    async_create_comment=self._record,
                )
            )
        )

    async def _record(self, owner: str, repo: str, number: object, **_: Any) -> None:
        self.numbers.append(number)


class _CommentClient:
    def __init__(self) -> None:
        self.comments: list[tuple[str, str, object, str]] = []

    async def api(self, _repo: str) -> SimpleNamespace:
        return SimpleNamespace(
            rest=SimpleNamespace(issues=SimpleNamespace(async_create_comment=self._comment))
        )

    async def _comment(self, owner: str, repo: str, number: object, *, body: str) -> None:
        self.comments.append((owner, repo, number, body))


def _projector(client: _Client | _IssueClient | _CommentClient) -> GitHubProjector:
    return GitHubProjector(client, "acme/widgets")  # pyright: ignore[reportArgumentType]


async def test_issue_writes_hand_githubkit_the_key_as_a_number() -> None:
    client = _IssueClient()
    projector = _projector(client)

    await projector.set_labels("40", ["factorial:build"])
    await projector.set_assignees("40", ["teammate"])
    await projector.comment("40", "Spec ready for review.")
    await projector.close("40")

    assert client.numbers == [40, 40, 40, 40]


async def test_a_pull_request_comment_goes_through_the_issue_comment_endpoint() -> None:
    client = _CommentClient()

    await _projector(client).comment_pr(101, "Changes requested")

    assert client.comments == [("acme", "widgets", 101, "Changes requested")]


async def test_a_merge_is_conditioned_on_the_sha_it_is_given() -> None:
    client = _Client("merge-sha")

    assert await _projector(client).merge_pr(7, sha="approved-sha") == "merge-sha"
    assert client.merges[0]["sha"] == "approved-sha"


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (405, "At least 1 approving review is required by reviewers with write access."),
        (409, "Head branch was modified. Review and try the merge again."),
    ],
)
async def test_github_declining_the_merge_is_a_refusal_in_its_own_words(
    status: int, message: str
) -> None:
    client = _Client(_failed(status, {"message": message}))

    with pytest.raises(MergeRefused) as refused:
        await _projector(client).merge_pr(7, sha="approved-sha")

    assert refused.value.status == status
    assert refused.value.message == message


async def test_a_refusal_without_a_message_still_says_something() -> None:
    client = _Client(_failed(405, {}))

    with pytest.raises(MergeRefused) as refused:
        await _projector(client).merge_pr(7, sha="approved-sha")

    assert refused.value.message == "HTTP 405"


async def test_a_long_refusal_is_cut_before_it_reaches_the_issue() -> None:
    client = _Client(_failed(405, {"message": "x" * 5_000}))

    with pytest.raises(MergeRefused) as refused:
        await _projector(client).merge_pr(7, sha="approved-sha")

    assert len(refused.value.message) == 300


@pytest.mark.parametrize("status", [403, 422, 500])
async def test_any_other_failure_still_fails_the_tick(status: int) -> None:
    client = _Client(_failed(status, {"message": "nope"}))

    with pytest.raises(RequestFailed):
        await _projector(client).merge_pr(7, sha="approved-sha")
