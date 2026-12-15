"""A ticket's live activity: each forge's history mapped to one shape, oldest first, and a read
that never writes. A stored comment would break design.md §2.9's one-stored-field rule silently."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import ActivityPage, activity_page
from orchestrator.adapters.keys import NUMERIC_KEYS, KeyGrammar
from orchestrator.api.deps import IssueReader, issue_reader_dependency
from orchestrator.api.issue_activity import WHOLE
from orchestrator.db.models import Event, Ticket
from orchestrator.github.host import GitHubTracker, github_activity
from orchestrator.gitlab.host import gitlab_activity
from tests.api_harness import build_app, client_for, make_settings, seed_project, seed_ticket

FIXTURES = Path(__file__).parent / "fixtures"
BOT = "factorial-test[bot]"


def test_github_timeline_maps_comments_labels_and_renames() -> None:
    timeline = json.loads((FIXTURES / "issue_activity_github.json").read_text())

    page = activity_page(github_activity(timeline, BOT), before=None, limit=100)

    assert [(i.kind, i.event) for i in page.items] == [
        ("comment", None),
        ("event", "labeled"),
        ("event", "renamed"),
    ]
    assert page.items[0].is_bot is False and page.items[1].labels == ("factorial:build",)
    assert page.items[1].is_bot is True
    assert page.items[2].detail == "Add a dark mode"
    assert page.older is None


def test_gitlab_notes_and_label_events_merge_oldest_first() -> None:
    raw = json.loads((FIXTURES / "issue_activity_gitlab.json").read_text())

    page = activity_page(
        gitlab_activity(raw["notes"], raw["label_events"], raw["state_events"], BOT),
        before=None,
        limit=100,
    )

    assert [i.at for i in page.items] == sorted(i.at for i in page.items)
    assert all(i.kind == "comment" for i in page.items if i.body)  # system notes dropped
    assert [(i.kind, i.event) for i in page.items] == [
        ("comment", None),
        ("event", "labeled"),
        ("event", "closed"),
        ("comment", None),
    ]
    assert page.items[-1].is_bot is True


@dataclass
class _Tracker:
    keys: KeyGrammar = NUMERIC_KEYS

    async def ticket(self, ref: str, key: str) -> None:
        return None

    def ticket_href(self, ref: str, key: str) -> str:
        return f"https://tracker.test/{ref}/{key}"


@dataclass
class _ActivityTracker(_Tracker):
    async def issue_activity(
        self, ref: str, key: str, *, before: str | None = None, limit: int = 100
    ) -> ActivityPage:
        timeline = json.loads((FIXTURES / "issue_activity_github.json").read_text())
        return activity_page(github_activity(timeline, BOT), before=before, limit=limit)


async def _counts(session: AsyncSession) -> tuple[int, int]:
    events = (await session.execute(select(func.count()).select_from(Event))).scalar_one()
    tickets = (await session.execute(select(func.count()).select_from(Ticket))).scalar_one()
    return events, tickets


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_reading_activity_writes_nothing_to_the_database(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    project = await seed_project(async_session, repo="acme/widgets")
    ticket = await seed_ticket(async_session, project, external_key="7")
    app = build_app(make_settings(), async_session)
    reader = IssueReader(_ActivityTracker(), "acme/widgets")  # type: ignore[arg-type]
    app.dependency_overrides[issue_reader_dependency] = lambda: reader
    before = await _counts(async_session)

    async with client_for(app) as client:
        response = await client.get(f"/api/tickets/{ticket.id}/issue/activity", headers=auth)

    assert response.status_code == 200
    assert [item["kind"] for item in response.json()["items"]] == ["comment", "event", "event"]
    assert await _counts(async_session) == before
    assert not async_session.new and not async_session.dirty


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_tracker_without_activity_answers_501(
    async_session: AsyncSession, auth: dict[str, str]
) -> None:
    project = await seed_project(async_session, repo="acme/widgets")
    ticket = await seed_ticket(async_session, project, external_key="8")
    app = build_app(make_settings(), async_session)
    reader = IssueReader(_Tracker(), "acme/widgets")  # type: ignore[arg-type]
    app.dependency_overrides[issue_reader_dependency] = lambda: reader

    async with client_for(app) as client:
        response = await client.get(f"/api/tickets/{ticket.id}/issue/activity", headers=auth)

    assert response.status_code == 501
    assert response.json()["detail"] == "This ticket source doesn't serve issue activity."


async def test_github_reads_the_newest_timeline_pages_and_keeps_every_item() -> None:
    """A long timeline reads its first page for the `Link` header, then only the last ten."""
    asked: list[int] = []

    async def arequest(method: str, url: str, params: dict[str, int]) -> SimpleNamespace:
        page = params["page"]
        asked.append(page)
        batch = [
            {
                "event": "commented",
                "id": page * 1000 + n,
                "created_at": f"2026-01-{page:02d}T00:{n // 60:02d}:{n % 60:02d}Z",
                "user": {"login": "ann"},
                "body": "x",
            }
            for n in range(100)
        ]
        link = '<https://api.github.test/x?page=15>; rel="last"'
        return SimpleNamespace(json=lambda: batch, headers={"link": link})

    async def api(ref: str) -> SimpleNamespace:
        return SimpleNamespace(arequest=arequest)

    github = SimpleNamespace(client=SimpleNamespace(api=api), bot_login=BOT)
    tracker = GitHubTracker(github)  # type: ignore[arg-type]

    page = await tracker.issue_activity("acme/widgets", "7", limit=WHOLE)

    assert asked == [1, *range(6, 16)]
    assert len(page.items) == 1000
    assert page.items[0].id == "comment-6000" and page.items[-1].id == "comment-15099"
