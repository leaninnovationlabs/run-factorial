"""`project` — writing orchestrator state back to GitHub (design.md §3.1).

These are the only GitHub mutations the orchestrator makes. Agents make their own — their own
branch, their own PR — with their own per-run token (tech-stack decision 10); nothing here acts on
an agent's behalf.

GitHub is a *projection* of state the orchestrator owns (design.md §2 decision 2), so every
argument below is an already-resolved concrete value: template expansion (`{ticket}`,
`{roles.<name>}`, `{slug}`) belongs to the config layer, and a template reaching this module means
a layer boundary was crossed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final, Literal

from githubkit.exception import RequestFailed
from githubkit.utils import UNSET
from githubkit_schemas.latest.types import (
    ReposOwnerRepoIssuesIssueNumberPatchBodyPropAssigneesItemsOneof1Type as _AssigneeRef,
)

from orchestrator.adapters.labels import (
    BLOCKED_LABELS,
    DONE_LABELS,
    EXIT_LABELS,
    INTERRUPTED_LABELS,
    LABEL_BLOCKED,
    LABEL_DONE,
    LABEL_EXIT,
    LABEL_INTERRUPTED,
    LABEL_PREFIX,
    LABEL_PREFIXES,
    LABEL_WAITING,
    PARKING_LABELS,
    WAITING_LABELS,
    desired_status_labels,
    step_from_label,
    step_label,
)
from orchestrator.adapters.merges import MergeRefused, refusal_message
from orchestrator.github.client import GitHubClient
from orchestrator.github.errors import split_repo

__all__ = [
    "BLOCKED_LABELS",
    "DONE_LABELS",
    "EXIT_LABELS",
    "INTERRUPTED_LABELS",
    "LABEL_BLOCKED",
    "LABEL_DONE",
    "LABEL_EXIT",
    "LABEL_INTERRUPTED",
    "LABEL_PREFIX",
    "LABEL_PREFIXES",
    "LABEL_WAITING",
    "PARKING_LABELS",
    "WAITING_LABELS",
    "GitHubProjector",
    "MergeRefused",
    "desired_status_labels",
    "step_from_label",
    "step_label",
]

#: Heads a pull request comment that carries a reviewer's dashboard change request (design.md
#: §7.8). It is posted under the App's login, which `pr_comment_contains` otherwise trusts as
#: delivery evidence, so that predicate skips a comment that starts with this.
CHANGE_REQUEST_MARKER: Final = "<!-- factorial:change-request -->"


class GitHubProjector:
    """Mutations against one repository, as the App installation."""

    def __init__(self, client: GitHubClient, repo: str) -> None:
        self.repo = repo
        self._client = client
        self._owner, self._name = split_repo(repo)

    async def set_labels(self, key: str, labels: Iterable[str]) -> None:
        """Replace the issue's labels with exactly `labels` — pair with `desired_status_labels`,
        which is what keeps human-owned labels in the set."""
        api = await self._client.api(self.repo)
        await api.rest.issues.async_set_labels(
            self._owner, self._name, int(key), labels=sorted(labels)
        )

    async def set_assignees(self, key: str, users: Iterable[str]) -> None:
        """REPLACES the assignee list; it does not add to it.

        An outcome's `assign` replaces assignees so the ticket always sits with whoever must act
        next (design.md §4). `PATCH` rather than the add/remove pair, because replacement in one
        call cannot half-apply.
        """
        api = await self._client.api(self.repo)
        # The generated parameter is an invariant `list[str | <assignee ref>]`; widen the element
        # type here rather than letting the union leak into this module's signature.
        assignees: list[str | _AssigneeRef] = [login for login in sorted(users)]
        await api.rest.issues.async_update(
            self._owner, self._name, int(key), assignees=assignees
        )

    async def comment(self, key: str, body: str) -> None:
        """Announce a transition on the ticket. Callers post only on an actual state change —
        the loop runs every tick and would otherwise be a comment firehose."""
        api = await self._client.api(self.repo)
        await api.rest.issues.async_create_comment(self._owner, self._name, int(key), body=body)

    async def comment_pr(self, number: int, body: str) -> None:
        """Comment on a pull request: GitHub's issue-comment endpoint takes its number too."""
        api = await self._client.api(self.repo)
        await api.rest.issues.async_create_comment(self._owner, self._name, number, body=body)

    async def close(self, key: str) -> None:
        """Close the ticket at `terminal.actions.closeTicket` (design.md §4).

        Separate from `set_labels` because closing is the one projection that is not a
        convergence: a human reopening a closed issue is observed input, and the loop must not
        fight it — only the terminal step closes.
        """
        api = await self._client.api(self.repo)
        await api.rest.issues.async_update(self._owner, self._name, int(key), state="closed")

    async def merge_pr(
        self,
        number: int,
        *,
        merge_method: Literal["merge", "squash", "rebase"] = "squash",
        commit_title: str | None = None,
        sha: str | None = None,
    ) -> str:
        """Merge an approved PR at a gate's `onApprove` (design.md §4). Returns the merge sha.

        `sha` is the commit the approval was given on, and GitHub merges only while the head is
        still there, so nothing pushed after the approval lands. `main` being protected and the
        App being unable to approve its own PR is what structurally prevents a bad merge
        (design.md §7.3) — this call only exercises it.

        Raises `MergeRefused` when GitHub declines: 405 (branch protection, conflicts, a merge
        method the repo forbids) and 409 (the head moved off `sha`).
        """
        api = await self._client.api(self.repo)
        try:
            result = await api.rest.pulls.async_merge(
                self._owner,
                self._name,
                number,
                merge_method=merge_method,
                commit_title=commit_title if commit_title is not None else UNSET,
                sha=sha if sha is not None else UNSET,
            )
        except RequestFailed as exc:
            status = exc.response.status_code
            if status not in _MERGE_REFUSALS:
                raise
            raise MergeRefused(status, _refusal_message(exc)) from exc
        return result.parsed_data.sha


#: The merge endpoint's answers for "not now": the PR cannot be merged as it stands (405), or
#: its head is no longer the requested `sha` (409). Every other failure is infrastructure.
_MERGE_REFUSALS: Final = frozenset({405, 409})

def _refusal_message(exc: RequestFailed) -> str:
    try:
        body = exc.response.json()
    except Exception:  # a refusal with no JSON body still has to say something
        body = None
    return refusal_message(exc.response.status_code, body)
