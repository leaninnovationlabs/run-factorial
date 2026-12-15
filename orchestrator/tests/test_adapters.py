"""Tracker/Forge split: the composite snapshot, the kind default, and the view wrappers."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from githubkit.exception import RequestFailed
from githubkit.response import Response

from orchestrator.adapters import (
    Bindings,
    BranchState,
    CheckRunState,
    CommentState,
    CompositeStateSource,
    Forge,
    IssueState,
    ProjectBindings,
    PullRequestState,
    ReviewState,
    ReviewVerdict,
    SeededIssue,
    SnapshotState,
    SourceForge,
    SourceTracker,
    StateSource,
    Tracker,
    forge_kind_of,
    is_code_host,
    registered_forges,
    views_from_source,
)
from orchestrator.adapters.keys import KeyGrammar, issue_number
from orchestrator.adapters.registry import display_for_settings, tracker_display
from orchestrator.github.client import GitHubClient
from orchestrator.github.contents import RepoContents
from orchestrator.github.host import GitHubBundle, GitHubForge, GitHubTracker
from orchestrator.github.observer import GitHubStateSource
from orchestrator.github.state import SnapshotState as GithubSnapshotState
from orchestrator.gitlab.client import GitLabError
from orchestrator.gitlab.host import GitLabTracker
from orchestrator.gitlab.observer import gitlab_views
from orchestrator.settings import GitLabSettings
from orchestrator.worker.context import ProjectGitHub
from orchestrator.worker.parked import InMemoryParked, ParkedListings
from runtime.gitlab_delivery import gitlab_delivery_author
from tests.reference_tracker import REFERENCE_KEYS, REFERENCE_KIND

TRACKER_ISSUE = IssueState(
    key="99",
    title="Jira ticket",
    body="from the tracker",
    state="open",
    labels=frozenset({"factorial:refine"}),
    assignees=("alice",),
)

FORGE_ISSUE = IssueState(
    key="12",
    title="unused",
    body="",
    state="open",
    labels=frozenset(),
    assignees=(),
)


def _tracker_snapshot() -> SnapshotState:
    return SnapshotState(
        repo="ignored/tracker",
        issue_state=TRACKER_ISSUE,
        issue_comment_states=(
            CommentState(
                author="factory-bot",
                body="Evidence Pack",
                created_at="2026-10-29T00:00:00Z",
            ),
        ),
    )


def _forge_snapshot() -> SnapshotState:
    return SnapshotState(
        repo="acme/app",
        issue_state=FORGE_ISSUE,
        branch_states=(BranchState(name="spec/99-jira", sha="aaa"),),
        pull_request_states=(
            PullRequestState(
                number=7,
                head_ref="spec/99-jira",
                base_ref="main",
                head_sha="aaa",
                state="open",
                merged=False,
                url="https://github.com/acme/app/pull/7",
            ),
        ),
        files_by_ref={"spec/99-jira": ("docs/spec.md",)},
        check_runs_by_sha={
            "aaa": (CheckRunState(name="ci", status="completed", conclusion="success"),)
        },
        pr_comment_states_by_number={
            7: (CommentState(author="reviewer", body="lgtm", created_at="2026-10-29T01:00:00Z"),)
        },
        review_states_by_number={
            7: (ReviewState(author="reviewer", body="ok", created_at="2026-10-29T01:00:00Z"),)
        },
        review_verdicts_by_number={7: ReviewVerdict(approvals=("reviewer",))},
        permissions_by_login={"reviewer": "write"},
    )


def test_github_state_reexports_the_same_objects() -> None:
    """Existing `orchestrator.github.state` imports keep working and name the moved types."""
    assert GithubSnapshotState is SnapshotState


def test_views_and_composite_satisfy_the_protocols() -> None:
    tracker, forge = views_from_source(_tracker_snapshot(), bot_login="factory-bot")
    source = CompositeStateSource(tracker, forge)
    assert isinstance(tracker, Tracker)
    assert isinstance(forge, Forge)
    assert isinstance(source, StateSource)


def test_github_state_source_still_wraps() -> None:
    """The real observer splits into the same views a later composite will pair."""
    source = GitHubStateSource(GitHubClient(None), "acme/widgets", 42)
    tracker, forge = views_from_source(source, bot_login="factorial[bot]")
    assert isinstance(CompositeStateSource(tracker, forge), StateSource)
    assert forge.repo == "acme/widgets"


@pytest.mark.parametrize(
    ("tracker_kind", "settings", "expected"),
    [
        (None, None, "github"),
        ("", None, "github"),
        ("github", None, "github"),
        ("gitlab", None, "gitlab"),
        ("nosuch", None, None),
        ("nosuch", {"forge": "github"}, "github"),
        ("github", {"forge": "gitlab"}, "github"),
        ("gitlab", {"forge": "github"}, "gitlab"),
        (None, {"forge": "gitlab"}, "gitlab"),
        ("", {"forge": "gitlab"}, "gitlab"),
        (None, {"forge": "nosuch"}, "github"),
        ("github", {"forge": "nosuch"}, "github"),
        ("nosuch", {"forge": "nosuch"}, None),
    ],
)
def test_forge_kind_of_defaults(
    tracker_kind: str | None, settings: dict[str, object] | None, expected: str | None
) -> None:
    assert forge_kind_of(tracker_kind, settings) == expected


def test_a_github_project_does_not_link_to_the_gitlab_host_it_left() -> None:
    """Switching the ticket source back to GitHub keeps `settings.gitlab`, which must not move
    the project's links onto the GitLab host."""
    left = {"forge": "gitlab", "gitlab": {"base_url": "https://gitlab.example.com"}}
    github = display_for_settings("github", left)
    assert github.origin == "https://github.com"
    assert tracker_display("github", "acme/app", left).ticket_href("7") == (
        "https://github.com/acme/app/issues/7"
    )
    assert tracker_display("gitlab", "grp/app", left).ticket_href("7") == (
        "https://gitlab.example.com/grp/app/-/issues/7"
    )
    assert display_for_settings("gitlab", left).origin == "https://gitlab.example.com"
    assert "issue_path" not in github.payload()


def test_only_github_and_gitlab_are_forges() -> None:
    assert is_code_host("github")
    assert is_code_host("gitlab")
    assert not is_code_host("nosuch")
    assert set(registered_forges()) == {"github", "gitlab"}


async def test_composite_reads_issue_from_tracker_and_code_from_forge() -> None:
    tracker = SourceTracker(_tracker_snapshot(), bot_login="factory-bot")
    forge = SourceForge(_forge_snapshot(), bot_login="factorial[bot]")
    source = CompositeStateSource(tracker, forge)

    assert source.repo == "acme/app"
    assert await source.issue() is TRACKER_ISSUE
    comments = await source.issue_comments()
    assert [c.author for c in comments] == ["factory-bot"]
    assert [b.name for b in await source.branches()] == ["spec/99-jira"]
    pulls = await source.pull_requests()
    assert [p.number for p in pulls] == [7]
    assert list(await source.files("spec/99-jira")) == ["docs/spec.md"]
    assert [c.name for c in await source.check_runs("aaa")] == ["ci"]
    assert [c.author for c in await source.pr_comments(7)] == ["reviewer"]
    assert [r.author for r in await source.pr_reviews(7)] == ["reviewer"]
    assert await source.pr_review_verdict(7) == ReviewVerdict(approvals=("reviewer",))
    assert await source.repo_permission("reviewer") == "write"
    assert await source.files("missing") == ()
    assert await source.pr_review_verdict(999) == ReviewVerdict()


async def test_seeded_issue_still_wraps_a_composite() -> None:
    source = CompositeStateSource(
        SourceTracker(_tracker_snapshot()), SourceForge(_forge_snapshot())
    )
    seeded = SeededIssue(inner=source, seed=FORGE_ISSUE)
    assert await seeded.issue() is FORGE_ISSUE
    assert [b.name for b in await seeded.branches()] == ["spec/99-jira"]


def test_delivery_author_is_on_each_view() -> None:
    tracker, forge = views_from_source(_tracker_snapshot(), bot_login="factory-bot")
    assert tracker.is_delivery_author("factory-bot")
    assert tracker.is_delivery_author("Factory-Bot")
    assert not tracker.is_delivery_author("alice")
    assert not SourceTracker(_tracker_snapshot()).is_delivery_author("factory-bot")
    assert forge.is_delivery_author("factory-bot")
    assert not forge.is_delivery_author("reviewer")


def test_gitlab_views_use_the_run_bot_fence() -> None:
    tracker, forge = gitlab_views(_tracker_snapshot(), bot_login="factory-gitlab")
    assert tracker.is_delivery_author("factory-gitlab")
    assert tracker.is_delivery_author("project_12_bot_ab12")
    assert not tracker.is_delivery_author("alice")
    assert forge.is_delivery_author("project_12_bot_ab12")
    assert gitlab_delivery_author("project_12_bot_ab12", "") is True


#: A host-kind check: the enum member, an `==`/`!=` between a host literal and a kind or forge
#: name or a call's result, or an isinstance against a GitHub or GitLab type. Comparing a
#: settings key (`k != "github"`) is not one.
_HOST_KIND_CHECK = re.compile(
    r"TicketSourceKind\.GIT(?:HUB|LAB)"
    r"""|(?:\b\w*(?:kind|forge)\w*|\))\s*[!=]=\s*["'](?:gitlab|github)["']"""
    r"""|["'](?:gitlab|github)["']\s*[!=]="""
    r"|isinstance\([^\n]*Git(?:Lab|Hub)"
)

_SOURCE = Path(__file__).resolve().parents[1] / "src" / "orchestrator"
_ADAPTER_HOMES = frozenset(
    {_SOURCE / "github", _SOURCE / "gitlab", _SOURCE / "adapters" / "registry.py"}
)

#: The checks left outside the adapter homes, each about the code host alone: `(path under
#: src/orchestrator, the stripped line, why)`. A line listed twice may appear twice. A check that
#: picks a tracker by a code host's kind never belongs here: it goes through the registry.
_ALLOWED: tuple[tuple[str, str, str], ...] = (
    (
        "api/deps.py",
        'if await project_forge(session, project) == "gitlab":',
        "_forge_clients hands the config commit writer the one code host's client.",
    ),
    (
        "api/routes/assistant.py",
        'if project is None or forge_of(project, source.kind if source else None) != "gitlab"',
        "The GitLab read proxy serves only a project whose code is on GitLab.",
    ),
    (
        "api/routes/pages.py",
        'if await project_forge(session, project) == "gitlab":',
        "A run's page is a file on the code host's branch.",
    ),
    (
        "api/routes/runs.py",
        'gitlab = await project_forge(session, project) == "gitlab"',
        "An output's file link points into the code repository.",
    ),
    (
        "api/services/inputs.py",
        'gitlab = await project_forge(session, project) == "gitlab"',
        "An input file's link points into the code repository.",
    ),
    (
        "api/routes/webhooks.py",
        'if forge_kind_for(project, kind) != "gitlab":',
        "A GitLab delivery feeds only the projects whose code is on GitLab.",
    ),
    (
        "api/services/adoption.py",
        'if await project_forge(session, project) == "gitlab":',
        "The compare link is the code host's.",
    ),
    (
        "api/services/config.py",
        'forge: Forge = "gitlab" if host.kind == "gitlab" else "github"',
        "Config files live in the code repository, so their catalog is the code host's.",
    ),
    (
        "api/services/repository_search.py",
        'if change.kind == "gitlab":',
        "A typed connection's kind names the code host the search asks.",
    ),
    (
        "api/services/repository_search.py",
        'if change.kind == "gitlab":',
        "A stored connection's kind names the code host the search asks.",
    ),
    (
        "api/services/repository_search.py",
        'if await project_forge(session, project) != "gitlab":',
        "A stored GitLab credential is offered only by a project whose code is on GitLab.",
    ),
    (
        "api/services/repository_search.py",
        'forge = "GitLab" if change.kind == "gitlab" else "GitHub"',
        "The search's errors name the code host it asked.",
    ),
    (
        "api/services/repository_search.py",
        'found = _Found(_GITLAB_NAME if change.kind == "gitlab" else _GITHUB_NAME)',
        "A repository's name is read in the code host's spelling.",
    ),
    (
        "assistant/github_token.py",
        'if entry.forge == "github" and entry.expires_at > now and wanted in entry.repos:',
        "A read token is a code host's, and only a GitHub entry carries one.",
    ),
    (
        "assistant/github_token.py",
        '(e.bot_login for e in self._entries if e.forge == "github" and e.bot_login), ""',
        "The App's bot login is a GitHub entry's.",
    ),
    (
        "assistant/github_token.py",
        'gitlab = item.get("forge") == "gitlab"',
        "The API's read entries name the code host they read.",
    ),
    (
        "forge/host.py",
        'if forge_kind_of(tracker_kind, bag) == "gitlab":',
        "A forge host is the code host's origin.",
    ),
)


def _kind_checks(root: Path, skipped: frozenset[Path]) -> Counter[tuple[str, str]]:
    """Each host-kind check under `root` and outside `skipped`, as `(path under root, stripped
    line)`, counted so a second copy of an allowed line is not hidden by the first."""
    found: Counter[tuple[str, str]] = Counter()
    for path in sorted(root.rglob("*.py")):
        if path in skipped or not skipped.isdisjoint(path.parents):
            continue
        for line in path.read_text().splitlines():
            if _HOST_KIND_CHECK.search(line):
                found[path.relative_to(root).as_posix(), line.strip()] += 1
    return found


def _allowed_lines() -> Counter[tuple[str, str]]:
    return Counter((path, line) for path, line, _ in _ALLOWED)


def test_no_host_kind_checks_outside_adapter_packages() -> None:
    """A check on a host's kind belongs in github/, gitlab/ and the registry; a forge-only check
    elsewhere is listed with its reason, and nothing may pick a tracker by a code host's kind."""
    offenders = _kind_checks(_SOURCE, _ADAPTER_HOMES) - _allowed_lines()
    assert sorted(offenders.elements()) == []


def test_every_allowed_check_still_exists() -> None:
    """An entry outlives its line only until this fails, so the list cannot rot."""
    assert all(reason.strip() for _, _, reason in _ALLOWED)
    gone = _allowed_lines() - _kind_checks(_SOURCE, _ADAPTER_HOMES)
    assert sorted(gone.elements()) == []


@pytest.mark.parametrize(
    "line",
    [
        "if source.kind == TicketSourceKind.GITLAB:",
        'if tick.source_kind == "gitlab":',
        'if forge_of(source) != "github":',
        'if "gitlab" == kind:',
        "if isinstance(ctx.source, GitLabStateSource):",
    ],
)
def test_the_host_kind_guard_catches_each_shape(line: str) -> None:
    assert _HOST_KIND_CHECK.search(line)


def test_the_host_kind_guard_lets_a_settings_key_pass() -> None:
    line = 'kept = {k: v for k, v in settings.items() if k != "github"}'
    assert not _HOST_KIND_CHECK.search(line)


async def test_bindings_pair_a_tracker_with_a_different_forge() -> None:
    """A tracker that hosts no code plus the GitHub forge share one snapshot, the tracker read at
    its own reference with a key that is not a number, the forge at the project's repository."""

    class FakeTracker:
        kind = REFERENCE_KIND
        bot_login = "reference-bot"
        keys: KeyGrammar = REFERENCE_KEYS
        observed: tuple[str, str] | None = None

        def observe(self, repo: str, key: str) -> SourceTracker:
            self.observed = (repo, key)
            return SourceTracker(_tracker_snapshot(), bot_login=self.bot_login)

        def writes(self, repo: str) -> object:
            del repo
            return "tracker-writes"

        def media(self, repo: str) -> None:
            del repo
            return None

        def media_refs(self, text: str) -> tuple[()]:
            del text
            return ()

        def is_delivery_author(self, login: str) -> bool:
            return login == self.bot_login

        async def candidates(self, repo: str) -> tuple[IssueState, ...]:
            del repo
            return (TRACKER_ISSUE,)

        async def listed_ticket(self, ref: str, key: str, labels: object, listings: object) -> None:
            del ref, key, labels, listings
            return None

        def hold_until(self, ref: str) -> None:
            del ref
            return None

    class FakeForge:
        kind = "github"
        bot_login = "factorial[bot]"
        withheld_secrets: frozenset[str] = frozenset()

        def observe(self, repo: str) -> SourceForge:
            del repo
            return SourceForge(_forge_snapshot(), bot_login=self.bot_login)

        def writes(self, repo: str) -> object:
            del repo
            return "forge-writes"

        def contract(self, repo: str) -> object:
            del repo
            return "contract"

        def media(self, repo: str) -> None:
            del repo
            return None

        def is_delivery_author(self, login: str) -> bool:
            return login == self.bot_login

        def hold_until(self, repo: str) -> None:
            del repo
            return None

        async def trees(self, repo: str, sha: str) -> tuple[()]:
            del repo, sha
            return ()

        async def compare(self, repo: str, base: str, head: str) -> None:
            del repo, base, head
            return None

        async def grant_run_secrets(
            self, repo: str, run_id: int, **kwargs: object
        ) -> dict[str, object]:
            del repo, run_id, kwargs
            return {}

        async def release_run_credential(self, repo: str, run_id: int) -> None:
            del repo, run_id

        async def sweep_run_credentials(self, repo: str, *, active_run_ids: frozenset[int]) -> int:
            del repo, active_run_ids
            return 0

    tracker = FakeTracker()
    bindings = ProjectBindings(
        Bindings(tracker, FakeForge()),  # type: ignore[arg-type]
        code_repo="acme/app",
        tracker_ref="REF",
    )
    source = bindings.snapshot("REF-12")
    assert tracker.observed == ("REF", "REF-12")
    assert source.repo == "acme/app"
    assert await source.issue() is TRACKER_ISSUE
    assert [branch.name for branch in await source.branches()] == ["spec/99-jira"]
    assert not bindings.ticket_in_code_repo


class _NoTicketSource:
    """A session whose ticket-source lookup finds nothing, so the project defaults to GitHub."""

    async def execute(self, _statement: object) -> _NoTicketSource:
        return self

    def scalar_one_or_none(self) -> None:
        return None


def _bundle(client: GitHubClient) -> GitHubBundle:
    def state_source(repo: str, key: str | None) -> StateSource:
        return GitHubStateSource(client, repo, None if key is None else issue_number(key))

    return SimpleNamespace(  # type: ignore[return-value]
        client=client,
        state_source=state_source,
        projector=lambda _repo: None,
        media=None,
        trees=None,
        compare=None,
        contract_github=None,
        bot_login="factorial[bot]",
    )


def test_the_forge_observes_a_repository_and_no_ticket() -> None:
    forge = GitHubForge(_bundle(GitHubClient(None)))
    view = forge.observe("acme/app")
    assert view.repo == "acme/app"
    assert "listed_issue" not in dir(forge) and "full_source" not in dir(forge)


async def test_a_repository_source_refuses_an_issue_read() -> None:
    source = GitHubStateSource(GitHubClient(None), "acme/app", None)
    with pytest.raises(RuntimeError, match="observes no ticket"):
        await source.issue()


@pytest.mark.parametrize("key", ["012", "#12", "PROJ-12"])
def test_a_tracker_refuses_a_key_that_is_not_one_of_its_issues(key: str) -> None:
    client = GitHubClient(None)
    github = GitHubTracker(ProjectGitHub.over(client, RepoContents(client), bot_login=""))
    gitlab = GitLabTracker(SimpleNamespace(settings=SimpleNamespace(bot_login="")))  # type: ignore[arg-type]
    for tracker in (github, gitlab):
        with pytest.raises(ValueError, match="is not a"):
            tracker.observe("acme/app", key)


async def test_the_parked_listing_is_the_trackers() -> None:
    listed = IssueState(
        key="12",
        title="",
        body="",
        state="open",
        labels=frozenset({"factorial:blocked"}),
        assignees=(),
    )
    listings = ParkedListings(lambda _c: InMemoryParked({"acme/issues": (listed,)}))
    tracker = GitHubTracker(_bundle(GitHubClient(None)))
    assert (
        await tracker.listed_ticket("acme/issues", "12", ("factorial:blocked",), listings)
        is listed
    )


def _request_failed(status: int) -> RequestFailed:
    request = httpx.Request("GET", "https://api.github.com/repos/acme/issues/issues/7")
    return RequestFailed(Response(httpx.Response(status, json={}, request=request), dict))


def _github_reading(failure: Exception | None) -> GitHubTracker:
    """A GitHub tracker whose ticket read raises `failure`, or answers `TRACKER_ISSUE` and one
    comment."""

    async def issue() -> IssueState:
        if failure is not None:
            raise failure
        return TRACKER_ISSUE

    async def issue_comments() -> tuple[CommentState, ...]:
        return (CommentState(author="ann", body="first", created_at="2026-12-01T00:00:00Z"),)

    bundle = _bundle(GitHubClient(None))
    bundle.state_source = lambda repo, _key: SimpleNamespace(  # type: ignore[misc]
        issue=issue, issue_comments=issue_comments, issue_home=repo
    )
    return GitHubTracker(bundle)


def _gitlab_refusing(failure: Exception) -> GitLabTracker:
    async def get(_path: str, **_params: object) -> object:
        raise failure

    client = SimpleNamespace(settings=GitLabSettings(base_url="https://gitlab.example"), get=get)
    return GitLabTracker(client)  # type: ignore[arg-type]


async def test_a_ticket_its_host_cannot_find_reads_as_none() -> None:
    """A 404 is no such ticket; any other refusal is the host's failure, never an absent one."""
    assert await _github_reading(None).ticket("acme/issues", "99") is TRACKER_ISSUE
    assert await _github_reading(_request_failed(404)).ticket("acme/issues", "7") is None
    assert await _gitlab_refusing(GitLabError("gone", status_code=404)).ticket("g/a", "7") is None
    with pytest.raises(RequestFailed):
        await _github_reading(_request_failed(502)).ticket("acme/issues", "7")
    with pytest.raises(GitLabError):
        await _gitlab_refusing(GitLabError("down", status_code=502)).ticket("g/a", "7")
    comments = await _github_reading(None).ticket_comments("acme/issues", "99")
    assert [c.body for c in comments] == ["first"]


def test_a_trackers_ticket_link_is_its_displays() -> None:
    github = GitHubTracker(_bundle(GitHubClient(None)))
    gitlab = _gitlab_refusing(GitLabError("unread"))
    on_gitlab = {"gitlab": {"base_url": "https://gitlab.example"}}
    assert github.ticket_href("acme/issues", "7") == (
        tracker_display("github", "acme/issues", {}).ticket_href("7")
    )
    assert gitlab.ticket_href("grp/app", "7") == (
        tracker_display("gitlab", "grp/app", on_gitlab).ticket_href("7")
    )
    assert gitlab.ticket_href("grp/app", "7") == "https://gitlab.example/grp/app/-/issues/7"


async def test_a_same_host_project_resolves_its_connection_once() -> None:
    """The tracker and forge of a GitHub project share one resolution, not one each: each
    resolution decrypts the project's credential."""
    from orchestrator.adapters import host_registries, resolve_project_bindings
    from orchestrator.db.models import Project

    resolved: list[int] = []

    async def github(_session: object, project: Project) -> object:
        resolved.append(project.id)
        return SimpleNamespace(client=SimpleNamespace(connection=None))

    trackers, forges = host_registries(github)  # type: ignore[arg-type]
    project = Project(id=7, settings={})
    bindings = await resolve_project_bindings(
        _NoTicketSource(),  # type: ignore[arg-type]
        project,
        trackers=trackers,
        forges=forges,
    )
    assert bindings is not None
    assert (bindings.tracker.kind, bindings.forge.kind) == ("github", "github")
    assert resolved == [7]


async def test_a_project_without_its_host_s_connection_has_no_binding() -> None:
    """Nothing falls back to another host: no GitHub connection means no binding at all."""
    from orchestrator.adapters import host_registries, resolve_project_bindings
    from orchestrator.db.models import Project

    async def unconnected(_session: object, _project: Project) -> None:
        return None

    trackers, forges = host_registries(unconnected)
    assert (
        await resolve_project_bindings(
            _NoTicketSource(),  # type: ignore[arg-type]
            Project(id=7, settings={}),
            trackers=trackers,
            forges=forges,
        )
        is None
    )


def test_the_status_vocabulary_lives_outside_the_github_package() -> None:
    from orchestrator import github
    from orchestrator.adapters import labels

    assert labels.LABEL_PREFIX == "factorial:"
    assert labels.PARKING_LABELS is github.PARKING_LABELS
    assert labels.desired_status_labels({"bug", "adlc:build"}, step="plan") == {
        "bug",
        "factorial:plan",
    }


_LABEL_NAME = r"(?:\bLABEL_|_LABELS\b|\bdesired_status_labels\b|\bstep_(?:label|from_label)\b)"
_LABEL_IMPORT = re.compile(
    r"^from orchestrator\.github(?:\.projector)? import "
    rf"(?:\([^)]*{_LABEL_NAME}[^)]*\)|[^\n(]*{_LABEL_NAME}[^\n]*)",
    re.M,
)


def _label_importers(root: Path) -> list[str]:
    return [
        str(path.relative_to(root))
        for part in ("worker", "predicates", "api")
        for path in sorted((root / part).rglob("*.py"))
        if _LABEL_IMPORT.search(path.read_text())
    ]


def test_the_worker_imports_no_label_from_the_github_package() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "orchestrator"
    assert _label_importers(root) == []


def test_the_label_import_check_sees_both_import_forms(tmp_path: Path) -> None:
    (tmp_path / "worker").mkdir()
    (tmp_path / "worker" / "one.py").write_text("from orchestrator.github import LABEL_DONE\n")
    (tmp_path / "worker" / "two.py").write_text(
        "from orchestrator.github import (\n    IssueState,\n    step_label,\n)\n"
    )
    (tmp_path / "worker" / "three.py").write_text(
        "from orchestrator.github import IssueState\nx = 'LABEL'\n"
    )
    (tmp_path / "worker" / "four.py").write_text("from orchestrator.github import PARKING_LABELS\n")
    (tmp_path / "worker" / "five.py").write_text(
        "from orchestrator.github.projector import (\n    IssueState,\n    EXIT_LABELS,\n)\n"
    )
    assert _label_importers(tmp_path) == [
        "worker/five.py",
        "worker/four.py",
        "worker/one.py",
        "worker/two.py",
    ]
