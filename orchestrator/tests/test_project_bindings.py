"""A project's tracker is read and written at the ticket source's reference and its code at the
project's repository, so a separate issues repository is never reached through the code
repository."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.adapters.bindings import Bindings, ProjectBindings
from orchestrator.adapters.keys import NUMERIC_KEYS, KeyGrammar
from orchestrator.adapters.labels import LABEL_EXIT
from orchestrator.adapters.registry import (
    host_registries,
    resolve_project_bindings,
    resolve_project_tracker,
)
from orchestrator.adapters.split import SourceForge, SourceTracker
from orchestrator.adapters.state import IssueState, SnapshotState, StateSource
from orchestrator.api import deps
from orchestrator.api.services.restarts import restart_preview
from orchestrator.db.models import Project, Ticket, TicketSource
from orchestrator.github.client import GitHubClient
from orchestrator.github.media import Fetched, ItemRef, MediaRef
from orchestrator.mcp_server import context
from orchestrator.mcp_server.context import McpDeps, ToolContext
from tests.api_harness import make_settings, seed_project, seed_ticket
from tests.reconcile_world import (
    MintingClient,
    World,
    _build_world,
    advance_to_gate,
    exited_via_label,
    request_changes,
    run_tick,
)
from tests.reference_tracker import REFERENCE_KIND, ReferenceTracker, reference_entry
from tests.test_routes_restart import on_lane_p
from tests.tracker_entries import registered

_TICKET_WRITES = frozenset({"set_labels", "set_assignees", "comment", "close"})

_ISSUE = IssueState(
    key="12",
    title="From the issues repository",
    body="",
    state="open",
    labels=frozenset(),
    assignees=(),
)


@dataclass(frozen=True)
class _RecordingTracker:
    seen: list[tuple[str, object]]
    kind: str = "github"
    keys: KeyGrammar = NUMERIC_KEYS

    def observe(self, ref: str, key: str) -> SourceTracker:
        self.seen.append(("tracker", (ref, key)))
        return SourceTracker(SnapshotState(repo=ref, issue_state=_ISSUE))

    async def ticket(self, ref: str, key: str) -> IssueState:
        self.seen.append(("ticket", (ref, key)))
        return _ISSUE

    def writes(self, ref: str) -> Any:
        return ("tracker writes", ref)


@dataclass(frozen=True)
class _RecordingForge:
    seen: list[tuple[str, object]]
    kind: str = "github"

    def observe(self, repo: str) -> SourceForge:
        self.seen.append(("forge", repo))
        return SourceForge(SnapshotState(repo=repo, issue_state=_ISSUE))

    def writes(self, repo: str) -> Any:
        return ("forge writes", repo)


def _bindings(*, kind: str, code_repo: str, tracker_ref: str) -> ProjectBindings:
    seen: list[tuple[str, object]] = []
    pair = Bindings(_RecordingTracker(seen, kind), _RecordingForge(seen, kind))  # type: ignore[arg-type]
    return ProjectBindings(pair, code_repo=code_repo, tracker_ref=tracker_ref)


async def _connected(_session: object, _project: Project) -> Any:
    return SimpleNamespace(client=GitHubClient(None), bot_login="factorial[bot]")


async def _no_connection(_session: object, _project: Project) -> None:
    return None


def _recording_hosts(seen: list[tuple[str, object]]) -> Callable[..., Any]:
    """`host_registries` whose GitHub tracker and forge record each read in `seen`."""

    def registries(_github: object, *, gitlab: object = None) -> Any:
        async def tracker(_session: object, _project: Project) -> _RecordingTracker:
            return _RecordingTracker(seen)

        async def forge(_session: object, _project: Project) -> _RecordingForge:
            return _RecordingForge(seen)

        return {"github": tracker}, {"github": forge}

    return registries


async def _no_github(_project: Project) -> None:
    return None


async def _issues_elsewhere(session: AsyncSession, ticket: Ticket) -> Project:
    """`ticket`'s project, its ticket source moved to `acme/issues`."""
    source = await session.get_one(TicketSource, ticket.ticket_source_id)
    source.external_ref = "acme/issues"
    await session.flush()
    return await session.get_one(Project, ticket.project_id)


async def test_a_separate_issues_repository_is_read_at_its_own_reference() -> None:
    seen: list[tuple[str, object]] = []
    bindings = ProjectBindings(
        Bindings(_RecordingTracker(seen), _RecordingForge(seen)),  # type: ignore[arg-type]
        code_repo="acme/app",
        tracker_ref="acme/issues",
    )
    source = bindings.snapshot("12")
    assert source.repo == "acme/app"
    assert seen == [("tracker", ("acme/issues", "12")), ("forge", "acme/app")]
    assert (await source.issue()) is _ISSUE
    assert not bindings.ticket_in_code_repo


def test_ticket_writes_go_to_the_trackers_reference_and_code_writes_to_the_repository() -> None:
    seen: list[tuple[str, object]] = []
    bindings = ProjectBindings(
        Bindings(_RecordingTracker(seen), _RecordingForge(seen)),  # type: ignore[arg-type]
        code_repo="acme/app",
        tracker_ref="acme/issues",
    )
    assert bindings.ticket_writes() == ("tracker writes", "acme/issues")
    assert bindings.code_writes() == ("forge writes", "acme/app")


def test_a_ticket_in_the_code_repository_is_recognised_ignoring_case() -> None:
    same = _bindings(kind="github", code_repo="Acme/App", tracker_ref="acme/app")
    separate = _bindings(kind="github", code_repo="acme/app", tracker_ref="acme/issues")
    assert same.ticket_in_code_repo
    assert not separate.ticket_in_code_repo


def test_a_tracker_of_another_kind_never_holds_the_ticket_in_the_code_repository() -> None:
    seen: list[tuple[str, object]] = []
    pair = Bindings(_RecordingTracker(seen, "jira"), _RecordingForge(seen))  # type: ignore[arg-type]
    bindings = ProjectBindings(pair, code_repo="acme/app", tracker_ref="acme/app")
    assert not bindings.ticket_in_code_repo


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_project_bindings_reads_the_sources_reference(
    async_session: AsyncSession,
) -> None:
    project = await seed_project(async_session, "acme/app")
    async_session.add(
        TicketSource(project_id=project.id, kind="github", external_ref="acme/issues")
    )
    await async_session.flush()
    trackers, forges = host_registries(_connected)
    found = await resolve_project_bindings(
        async_session, project, trackers=trackers, forges=forges
    )
    assert found is not None and (found.code_repo, found.tracker_ref) == ("acme/app", "acme/issues")


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_project_without_a_source_reads_its_tickets_in_its_own_repository(
    async_session: AsyncSession,
) -> None:
    project = await seed_project(async_session, "acme/app")
    trackers, forges = host_registries(_connected)
    found = await resolve_project_bindings(
        async_session, project, trackers=trackers, forges=forges
    )
    assert found is not None and (found.code_repo, found.tracker_ref) == ("acme/app", "acme/app")
    assert found.ticket_in_code_repo


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_the_tracker_alone_resolves_while_the_code_host_connection_is_missing(
    async_session: AsyncSession,
) -> None:
    project = await seed_project(async_session, "acme/app")
    project.settings = {"forge": "github"}
    async_session.add(TicketSource(project_id=project.id, kind=REFERENCE_KIND, external_ref="REF"))
    await async_session.flush()
    tracker = ReferenceTracker()
    with registered(reference_entry(tracker)):
        trackers, forges = host_registries(_no_connection)
        bound = await resolve_project_bindings(
            async_session, project, trackers=trackers, forges=forges
        )
        found = await resolve_project_tracker(async_session, project, trackers=trackers)
        tracker.connected = False
        unconnected = await resolve_project_tracker(
            async_session, project, trackers=host_registries(_no_connection)[0]
        )
    assert bound is None
    assert found == (tracker, "REF")
    assert unconnected is None


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_the_tracker_alone_is_read_at_the_sources_reference(
    async_session: AsyncSession,
) -> None:
    project = await seed_project(async_session, "acme/app")
    async_session.add(
        TicketSource(project_id=project.id, kind="github", external_ref="acme/issues")
    )
    await async_session.flush()
    trackers, _ = host_registries(_connected)
    found = await resolve_project_tracker(async_session, project, trackers=trackers)
    assert found is not None and (found[0].kind, found[1]) == ("github", "acme/issues")
    assert await resolve_project_tracker(async_session, project, trackers={}) is None


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_the_api_reads_a_ticket_where_its_tracker_keeps_it(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The description route's reader, as its dependency builds it: the issue at the ticket
    source's reference, and nothing of the code."""
    project = await seed_project(async_session, "acme/app")
    ticket = await seed_ticket(async_session, project, external_key="12")
    await _issues_elsewhere(async_session, ticket)
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(deps, "host_registries", _recording_hosts(seen))

    read = await deps.issue_reader_dependency(ticket.id, async_session, _no_github)

    assert read is not None
    assert read.tracker_ref == "acme/issues"
    assert await read(ticket.external_key) is _ISSUE
    assert seen == [("ticket", ("acme/issues", "12"))]


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_tools_restart_preview_reads_a_separate_issues_repository_there(
    async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart preview of the MCP tools and the assistant reads through the project's
    bindings, as the dashboard's does, and never the issue of the code repository."""
    ticket = await on_lane_p(async_session)
    project = await _issues_elsewhere(async_session, ticket)
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(context, "host_registries", _recording_hosts(seen))
    tools = ToolContext(
        session=async_session,
        settings=make_settings(),
        deps=McpDeps(),
        organization_id=project.organization_id,
    )

    await restart_preview(async_session, ticket, await tools.repo_reader(project))

    assert seen == [("tracker", ("acme/issues", "12")), ("forge", project.github_repo)]


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_tick_reads_the_ticket_in_the_issues_repository_and_the_code_in_its_own(
    world: World,
) -> None:
    async with world.sessions() as session:
        source = await session.get_one(TicketSource, world.source_id)  # type: ignore[attr-defined]
        source.external_ref = "acme/issues"
    reads: list[tuple[str, str | None]] = []

    def snapshot(repo: str, key: str | None) -> StateSource:
        reads.append((repo, key))
        return world.github.snapshot(world.repo, key)

    world.use_github(state_source=snapshot)
    await run_tick(world)
    assert {repo for repo, key in reads if key is not None} == {"acme/issues"}
    assert {repo for repo, key in reads if key is None} == {world.repo}


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_separate_issues_repository_is_reconciled_at_its_reference(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _build_world(maker, intake_repo="acme/issues")
    await advance_to_gate(world)
    await request_changes(world)
    await run_tick(world)
    assert world.github.issue_reads_by_repo == {"acme/issues": world.github.issue_reads}
    assert ("set_labels", "acme/issues") in world.projector.writes_by_repo
    assert ("comment_pr", world.repo) in world.projector.writes_by_repo
    writes = world.projector.writes_by_repo
    assert {repo for method, repo in writes if method in _TICKET_WRITES} == {"acme/issues"}
    assert {repo for method, repo in writes if method not in _TICKET_WRITES} == {world.repo}


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_parked_ticket_of_a_separate_issues_repository_is_listed_there(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _build_world(maker, intake_repo="acme/issues")
    await exited_via_label(world)
    reads_before = world.github.issue_reads

    await run_tick(world, listings=True)

    assert world.github.listing_calls == [("acme/issues", LABEL_EXIT)]
    assert world.github.issue_reads == reads_before


async def _mint(_repo: str, _permissions: object) -> str:
    return "ghs_faketoken"


class _HeldClient(MintingClient):
    """Holds every call on one repository, as a spent rate limit holds its credential."""

    def __init__(self, held: str) -> None:
        super().__init__(_mint)
        self._held = held

    def backoff_until(self, repo: str) -> datetime | None:
        return datetime.now(UTC) + timedelta(hours=1) if repo == self._held else None


@pytest.mark.postgres
@pytest.mark.asyncio(loop_scope="session")
async def test_a_separate_issues_repository_holds_its_tickets_while_its_limit_is_spent(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _build_world(maker, intake_repo="acme/issues")
    world.use_github(client=_HeldClient("acme/issues"))

    await run_tick(world)

    assert world.adapter.spawns == []
    assert world.github.issue_reads == 0


class _Media:
    """A media source that records which reference it was made for and what it was asked."""

    def __init__(self, side: str, made: list[tuple[str, str]], asked: list[str]) -> None:
        self.side, self.made, self.asked = side, made, asked

    async def resolve(self, wanted: Any) -> tuple[Any, ...]:
        self.asked.extend(f"{self.side}:{ref.asset}" for _, ref in wanted)
        return tuple(
            Fetched(ref, "image/png", f"{self.side}:{ref.asset}".encode(), "0" * 64)
            for _, ref in wanted
        )


def _ref(asset: str) -> MediaRef:
    return MediaRef("external", f"https://img.example/{asset}.png", asset)


def _media_bindings(
    *, tracker_kind: str, tracker_ref: str, code_repo: str
) -> tuple[ProjectBindings, list[tuple[str, str]], list[str]]:
    made: list[tuple[str, str]] = []
    asked: list[str] = []

    def factory(side: str) -> Callable[[str], _Media]:
        def make(ref: str) -> _Media:
            made.append((side, ref))
            return _Media(side, made, asked)

        return make

    @dataclass(frozen=True)
    class Tracker(_RecordingTracker):
        def media(self, ref: str) -> Any:
            return factory("tracker")

        def media_refs(self, text: str) -> tuple[MediaRef, ...]:
            return tuple(_ref(word) for word in text.split())

    @dataclass(frozen=True)
    class Forge(_RecordingForge):
        def media(self, repo: str) -> Any:
            return factory("forge")

        def media_refs(self, text: str) -> tuple[MediaRef, ...]:
            return tuple(_ref(word) for word in text.split())

    pair = Bindings(Tracker([], tracker_kind), Forge([], "github"))  # type: ignore[arg-type]
    return ProjectBindings(pair, code_repo=code_repo, tracker_ref=tracker_ref), made, asked


async def test_ticket_images_come_from_the_tracker_and_review_images_from_the_code_host() -> None:
    bindings, made, asked = _media_bindings(
        tracker_kind="gitlab", tracker_ref="acme/issues", code_repo="acme/app"
    )
    media = bindings.media()
    assert media is not None
    got = await media("ignored").resolve(
        [
            (ItemRef("issue", "12"), _ref("a")),
            (ItemRef("issue_comment", "7", 3, on_ticket=False), _ref("b")),
            (ItemRef("issue_comment", "12", 4), _ref("c")),
        ]
    )
    assert [g.content for g in got] == [b"tracker:a", b"forge:b", b"tracker:c"]
    assert sorted(made) == [("forge", "acme/app"), ("tracker", "acme/issues")]
    assert sorted(asked) == ["forge:b", "tracker:a", "tracker:c"]


async def test_media_of_a_ticket_in_the_code_repository_is_one_source_as_before() -> None:
    bindings, made, asked = _media_bindings(
        tracker_kind="github", tracker_ref="Acme/App", code_repo="acme/app"
    )
    media = bindings.media()
    assert media is not None
    await media("acme/app").resolve(
        [
            (ItemRef("issue", "12"), _ref("a")),
            (ItemRef("issue_comment", "7", 3, on_ticket=False), _ref("b")),
        ]
    )
    assert made == [("tracker", "acme/app")]
    assert asked == ["tracker:a", "tracker:b"]


def test_media_refs_are_both_parsers_refs_once_each() -> None:
    bindings, _, _ = _media_bindings(
        tracker_kind="gitlab", tracker_ref="acme/issues", code_repo="acme/app"
    )
    assert [r.asset for r in bindings.media_refs("a b a c")] == ["a", "b", "c"]


async def test_gitlab_ticket_uploads_are_fetched_from_the_issues_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    from orchestrator.gitlab.host import GitLabForge, GitLabTracker
    from orchestrator.gitlab.media import GitLabMedia, gitlab_media_refs
    from orchestrator.settings import GitLabSettings

    targets: list[tuple[str, str]] = []

    async def download(self: GitLabMedia, http: Any, ref: MediaRef, origin: str, token: str) -> Any:
        targets.append((self._repo, ref.origin))
        return Fetched(ref, "image/png", b"x", "0" * 64)

    monkeypatch.setattr(GitLabMedia, "_download", download)
    client = SimpleNamespace(
        settings=GitLabSettings(base_url="https://gitlab.example", token=SecretStr("glpat-test"))
    )
    pair = Bindings(GitLabTracker(client), GitLabForge(client))  # type: ignore[arg-type]
    bindings = ProjectBindings(pair, code_repo="acme/app", tracker_ref="acme/issues")
    media = bindings.media()
    assert media is not None
    ticket_image, review_image = (
        gitlab_media_refs("![a](/uploads/aaa/t.png)")[0],
        gitlab_media_refs("![b](/uploads/bbb/r.png)")[0],
    )
    await media("acme/app").resolve(
        [
            (ItemRef("issue", "12"), ticket_image),
            (ItemRef("issue_comment", "3", 9, on_ticket=False), review_image),
        ]
    )
    assert targets == [
        ("acme/issues", "/uploads/aaa/t.png"),
        ("acme/app", "/uploads/bbb/r.png"),
    ]


async def test_one_run_limit_covers_both_sides_of_the_media() -> None:
    from dataclasses import replace

    from orchestrator.adapters.bindings import RoutedMedia
    from orchestrator.github.media import MediaLimits, Unavailable

    asked: list[str] = []
    made: list[tuple[str, str]] = []
    source = _Media("s", made, asked)
    limits = MediaLimits(images=2, run_bytes=3 * 1024 * 1024)
    media = RoutedMedia(source, source, limits)
    wanted = [
        (ItemRef("issue", "1"), _ref("a")),
        (ItemRef("issue_comment", "9", 1, on_ticket=False), _ref("b")),
        (ItemRef("issue", "1"), _ref("c")),
        (ItemRef("issue_comment", "9", 2, on_ticket=False), _ref("d")),
    ]
    got = await media.resolve(wanted)
    assert [isinstance(g, Unavailable) for g in got] == [False, False, True, True]
    assert [g.reason for g in got[2:]] == ["over the 2-image limit"] * 2  # type: ignore[union-attr]

    big = replace(limits, images=20, run_bytes=1)
    got = await RoutedMedia(source, source, big).resolve(wanted[:2])
    assert [g.reason for g in got] == ["over the 0 MB run limit"] * 2  # type: ignore[union-attr]


async def test_the_media_time_budget_is_one_across_both_sides() -> None:
    import asyncio

    from orchestrator.adapters.bindings import RoutedMedia
    from orchestrator.github.media import MediaLimits, MediaTransient

    class Slow:
        async def resolve(self, wanted: Any) -> tuple[Any, ...]:
            await asyncio.sleep(0.15)
            return tuple(None for _ in wanted)

    media = RoutedMedia(Slow(), Slow(), MediaLimits(budget_seconds=0.2))
    with pytest.raises(MediaTransient):
        await media.resolve(
            [
                (ItemRef("issue", "1"), _ref("a")),
                (ItemRef("issue_comment", "9", 1, on_ticket=False), _ref("b")),
            ]
        )
