"""Opening a ticket on the GitLab tracker: the GitHub tracker's twin for a GitLab ticket
source."""

from __future__ import annotations

from datetime import UTC, datetime

from orchestrator.gitlab.host import GitLabTracker


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []

    async def paginate(self, url: str, **params: object) -> list[object]:
        self.calls.append(("GET", url, params))
        if url.endswith("/members/all"):
            return [{"id": 9, "username": "operator", "access_level": 30}]
        if url.endswith("/labels"):
            return [{"name": "factorial:new"}]
        return []

    async def get(self, url: str, **params: object) -> object:
        self.calls.append(("GET", url, params))
        if url.endswith("/issues") and params.get("author_username") == "bot":
            return [
                {
                    "iid": 4,
                    "title": "Do the thing",
                    "description": "body\n<!-- factorial-request:abc -->",
                    "state": "opened",
                    "labels": ["factorial:new"],
                    "assignees": [{"username": "operator"}],
                }
            ]
        if url.endswith("/issues/7"):
            return {
                "iid": 7,
                "title": "Do the thing",
                "description": "body",
                "state": "opened",
                "labels": ["factorial:new"],
                "assignees": [{"username": "operator"}],
            }
        return []

    async def request(
        self, method: str, path: str, *, params: object = None, json: object = None
    ) -> object:
        self.calls.append((method, path, json))
        return {"iid": 7}


async def test_create_opens_the_issue_with_labels_and_assignee() -> None:
    client = _Client()
    tracker = GitLabTracker(client)  # type: ignore[arg-type]

    assert await tracker.assignable("group/app", "operator") is True
    assert await tracker.labels("group/app") == frozenset({"factorial:new"})
    issue = await tracker.create_ticket(
        "group/app",
        title="Do the thing",
        body="body",
        labels=["factorial:new"],
        assignees=["operator"],
    )

    assert issue.key == "7"
    create = next(call for call in client.calls if call[0] == "POST")
    assert create[1] == "/projects/group%2Fapp/issues"
    assert create[2] == {
        "title": "Do the thing",
        "description": "body",
        "labels": "factorial:new",
        "assignee_ids": [9],
    }


async def test_find_marked_returns_the_earliest_matching_issue() -> None:
    client = _Client()
    tracker = GitLabTracker(client)  # type: ignore[arg-type]

    found = await tracker.find_marked(
        "group/app",
        "factorial-request:abc",
        creator="bot",
        since=datetime(2026, 10, 1, tzinfo=UTC),
    )

    assert found is not None
    assert found.key == "4"


class _TwoMarked(_Client):
    """One page holding two issues with one marker, iid 10 listed before iid 9."""

    async def get(self, url: str, **params: object) -> object:
        self.calls.append(("GET", url, params))
        if not url.endswith("/issues") or params.get("page") not in (None, 1):
            return []
        return [
            {
                "iid": iid,
                "title": "t",
                "description": "x\n<!-- factorial-request:abc -->",
                "state": "opened",
                "labels": [],
                "assignees": [],
            }
            for iid in (10, 9)
        ]


async def test_the_earliest_marked_issue_is_the_lowest_iid_not_the_first_text() -> None:
    """Keys are text, and "10" sorts before "9" as text: the original is the lower iid."""
    tracker = GitLabTracker(_TwoMarked())  # type: ignore[arg-type]

    found = await tracker.find_marked(
        "group/app",
        "factorial-request:abc",
        creator="bot",
        since=datetime(2026, 10, 1, tzinfo=UTC),
    )

    assert found is not None
    assert found.key == "9"
