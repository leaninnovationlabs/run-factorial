"""Tracker and Forge snapshot views, and the composite `StateSource` that pairs them.

`StateSource` mixes issue reads (where tickets live) with repository reads (where code lives).
A Jira project still keeps its code on GitHub or GitLab, so those halves must be chosen
apart. `CompositeStateSource` is the pairing: predicates keep calling `source.issue()` and
`source.branches()` and do not know which adapter answered.

These protocols are the observe half only; the writes are `TicketWrites` and `CodeWrites`
(`adapters/bindings.py`, tech-stack.md decision 90).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from orchestrator.adapters.state import (
    BranchState,
    CheckRunState,
    CommentState,
    IssueState,
    Mergeability,
    PullRequestState,
    RepoPermission,
    ReviewState,
    ReviewVerdict,
    StateSource,
)

__all__ = [
    "CompositeStateSource",
    "Forge",
    "SourceForge",
    "SourceTracker",
    "Tracker",
    "forge_kind_of",
    "login_matches",
    "views_from_source",
]


def login_matches(login: str, bot_login: str) -> bool:
    """GitHub's fence: the configured App login, case-insensitive. Blank matches nobody."""
    return bool(bot_login) and login.casefold() == bot_login.casefold()


def forge_kind_of(
    tracker_kind: str | None,
    settings: Mapping[str, object] | None = None,
) -> str | None:
    """Which code host this project uses.

    A ticket source that is also a forge decides (decision 118); the API keeps such a source on
    the Git source's host, so the two agree. Otherwise `settings["forge"]` decides — the Git
    source page's choice, set before any ticket source exists — and with none it is GitHub, or
    no forge at all for a tracker that hosts no code (`jira`). Which kinds host code is the
    registry's answer (`is_code_host`).
    """
    # Deferred: the registry imports this module.
    from orchestrator.adapters.registry import is_code_host

    if tracker_kind and is_code_host(tracker_kind):
        return tracker_kind
    raw = settings.get("forge") if settings is not None else None
    if isinstance(raw, str) and is_code_host(raw):
        return raw
    return None if tracker_kind else "github"


@runtime_checkable
class Tracker(Protocol):
    """Issue-side of one snapshot: the ticket, its conversation, and who may author delivery.

    `is_delivery_author` is the issue-comment fence: a Jira tracker must not treat a GitHub bot
    login as its own.
    """

    async def issue(self) -> IssueState: ...
    async def issue_comments(self) -> Sequence[CommentState]: ...
    def is_delivery_author(self, login: str) -> bool: ...


@runtime_checkable
class Forge(Protocol):
    """Code-host side of one snapshot: branches, PRs, checks, reviews, permissions.

    `is_delivery_author` is the PR-comment fence. `repo` is where code lives, which can
    differ from the tracker's project key.
    """

    @property
    def repo(self) -> str: ...

    async def branches(self) -> Sequence[BranchState]: ...
    async def pull_requests(self) -> Sequence[PullRequestState]: ...
    async def files(self, ref: str) -> Sequence[str]: ...
    async def file_text(self, ref: str, path: str) -> str | None: ...
    async def check_runs(self, sha: str) -> Sequence[CheckRunState]: ...
    async def pr_comments(self, number: int) -> Sequence[CommentState]: ...
    async def pr_reviews(self, number: int) -> Sequence[ReviewState]: ...
    async def pr_review_verdict(self, number: int) -> ReviewVerdict: ...
    async def pr_mergeability(self, number: int) -> Mergeability: ...
    async def pr_merged_by(self, number: int) -> str | None: ...

    @property
    def approvals_bound_to_head(self) -> bool: ...

    async def repo_permission(self, login: str) -> RepoPermission: ...
    def is_delivery_author(self, login: str) -> bool: ...


#: `(login, bot_login) -> whether login may carry factory delivery evidence`.
AuthorFence = Callable[[str, str], bool]


@dataclass(frozen=True, slots=True)
class SourceTracker:
    """Issue-side of an existing `StateSource`. Pair with a `SourceForge` to compose two hosts."""

    inner: StateSource
    bot_login: str = ""
    author: AuthorFence = login_matches

    async def issue(self) -> IssueState:
        return await self.inner.issue()

    async def issue_comments(self) -> Sequence[CommentState]:
        return await self.inner.issue_comments()

    def is_delivery_author(self, login: str) -> bool:
        return self.author(login, self.bot_login)


@dataclass(frozen=True, slots=True)
class SourceForge:
    """Code-host side of an existing `StateSource`."""

    inner: StateSource
    bot_login: str = ""
    author: AuthorFence = login_matches

    @property
    def repo(self) -> str:
        return self.inner.repo

    async def branches(self) -> Sequence[BranchState]:
        return await self.inner.branches()

    async def pull_requests(self) -> Sequence[PullRequestState]:
        return await self.inner.pull_requests()

    async def files(self, ref: str) -> Sequence[str]:
        return await self.inner.files(ref)

    async def file_text(self, ref: str, path: str) -> str | None:
        return await self.inner.file_text(ref, path)

    async def check_runs(self, sha: str) -> Sequence[CheckRunState]:
        return await self.inner.check_runs(sha)

    async def pr_comments(self, number: int) -> Sequence[CommentState]:
        return await self.inner.pr_comments(number)

    async def pr_reviews(self, number: int) -> Sequence[ReviewState]:
        return await self.inner.pr_reviews(number)

    async def pr_review_verdict(self, number: int) -> ReviewVerdict:
        return await self.inner.pr_review_verdict(number)

    async def pr_mergeability(self, number: int) -> Mergeability:
        return await self.inner.pr_mergeability(number)

    async def pr_merged_by(self, number: int) -> str | None:
        return await self.inner.pr_merged_by(number)

    @property
    def approvals_bound_to_head(self) -> bool:
        return self.inner.approvals_bound_to_head

    async def repo_permission(self, login: str) -> RepoPermission:
        return await self.inner.repo_permission(login)

    def is_delivery_author(self, login: str) -> bool:
        return self.author(login, self.bot_login)


def views_from_source(
    source: StateSource,
    *,
    bot_login: str = "",
    author: AuthorFence = login_matches,
) -> tuple[SourceTracker, SourceForge]:
    """Split one `StateSource` into the two views `CompositeStateSource` pairs. The caller keeps
    the half it needs: a tracker splits the snapshot of its ticket source, and a forge the
    snapshot of the code repository."""
    return (
        SourceTracker(source, bot_login=bot_login, author=author),
        SourceForge(source, bot_login=bot_login, author=author),
    )


@dataclass(frozen=True, slots=True)
class CompositeStateSource:
    """A `StateSource` whose issue half and code half can come from different adapters."""

    tracker: Tracker
    forge: Forge

    @property
    def repo(self) -> str:
        return self.forge.repo

    async def issue(self) -> IssueState:
        return await self.tracker.issue()

    async def issue_comments(self) -> Sequence[CommentState]:
        return await self.tracker.issue_comments()

    async def branches(self) -> Sequence[BranchState]:
        return await self.forge.branches()

    async def pull_requests(self) -> Sequence[PullRequestState]:
        return await self.forge.pull_requests()

    async def files(self, ref: str) -> Sequence[str]:
        return await self.forge.files(ref)

    async def file_text(self, ref: str, path: str) -> str | None:
        return await self.forge.file_text(ref, path)

    async def check_runs(self, sha: str) -> Sequence[CheckRunState]:
        return await self.forge.check_runs(sha)

    async def pr_comments(self, number: int) -> Sequence[CommentState]:
        return await self.forge.pr_comments(number)

    async def pr_reviews(self, number: int) -> Sequence[ReviewState]:
        return await self.forge.pr_reviews(number)

    async def pr_review_verdict(self, number: int) -> ReviewVerdict:
        return await self.forge.pr_review_verdict(number)

    async def pr_mergeability(self, number: int) -> Mergeability:
        return await self.forge.pr_mergeability(number)

    async def pr_merged_by(self, number: int) -> str | None:
        return await self.forge.pr_merged_by(number)

    @property
    def approvals_bound_to_head(self) -> bool:
        return self.forge.approvals_bound_to_head

    async def repo_permission(self, login: str) -> RepoPermission:
        return await self.forge.repo_permission(login)
