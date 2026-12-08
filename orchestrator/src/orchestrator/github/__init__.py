"""GitHub adapter: observe by polling, project state back (design.md §2 decision 1, §3.1).

- `app_owner`: the account that owns the deployment's GitHub App.
- `client`: the githubkit client per connection, and the per-run token mint.
- `connection`: a project's own GitHub credentials and their settings.
- `contents`: a repository's files read at a pinned commit.
- `contract`: the contract operations gate 1 runs, on githubkit.
- `errors`: the refusals of a connection, an App credential or a minted token.
- `files_pr`: seeding the config branch and committing builder changes to it.
- `host`: GitHub as a tracker and as a forge, for the registry.
- `issues`: opening an issue as the App.
- `media`: images in issue and pull-request text, fetched for a run.
- `observer`: the polling state source.
- `pool`: one client per set of GitHub credentials.
- `private_key`: whether a typed App private key loads quickly.
- `projector`: writing orchestrator state back to GitHub.
- `read_token`: the assistant's read-only token.
- `scopes`: the permission profiles and the granted-equals-requested check.
- `state`: the observed snapshot types.
"""

from __future__ import annotations

from orchestrator.github.client import GH_TOKEN_KEY, GitHubClient, InstallationAccess
from orchestrator.github.contents import RepoContents, RepoNotVisible
from orchestrator.github.contract import GitHubContractOps
from orchestrator.github.errors import TokenScopeNotGranted, refusal_reason, split_repo
from orchestrator.github.files_pr import commit_config_files, seed_config_branch
from orchestrator.github.media import GitHubMedia
from orchestrator.github.observer import (
    BranchProtection,
    GitHubStateSource,
    config_branch_rules,
    create_repo_label,
    list_issues,
    repo_branch_protection,
    repo_labels,
)
from orchestrator.github.projector import (
    BLOCKED_LABELS,
    CHANGE_REQUEST_MARKER,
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
    GitHubProjector,
    MergeRefused,
    desired_status_labels,
    step_from_label,
    step_label,
)
from orchestrator.github.scopes import APP_PERMISSIONS, PERMISSION_LEVEL_RANK, check_granted
from orchestrator.github.state import (
    BranchState,
    CheckRunState,
    IssueState,
    PullRequestState,
    ReviewVerdict,
    SnapshotState,
    StateSource,
)

__all__ = [
    "APP_PERMISSIONS",
    "BLOCKED_LABELS",
    "CHANGE_REQUEST_MARKER",
    "DONE_LABELS",
    "EXIT_LABELS",
    "GH_TOKEN_KEY",
    "INTERRUPTED_LABELS",
    "LABEL_BLOCKED",
    "LABEL_DONE",
    "LABEL_EXIT",
    "LABEL_INTERRUPTED",
    "LABEL_PREFIX",
    "LABEL_PREFIXES",
    "LABEL_WAITING",
    "PARKING_LABELS",
    "PERMISSION_LEVEL_RANK",
    "WAITING_LABELS",
    "BranchProtection",
    "BranchState",
    "CheckRunState",
    "GitHubClient",
    "GitHubContractOps",
    "GitHubMedia",
    "GitHubProjector",
    "GitHubStateSource",
    "InstallationAccess",
    "IssueState",
    "MergeRefused",
    "PullRequestState",
    "RepoContents",
    "RepoNotVisible",
    "ReviewVerdict",
    "SnapshotState",
    "StateSource",
    "TokenScopeNotGranted",
    "check_granted",
    "commit_config_files",
    "config_branch_rules",
    "create_repo_label",
    "desired_status_labels",
    "list_issues",
    "refusal_reason",
    "repo_branch_protection",
    "repo_labels",
    "seed_config_branch",
    "split_repo",
    "step_from_label",
    "step_label",
]
