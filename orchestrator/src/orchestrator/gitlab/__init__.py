"""GitLab adapter, gitlab.com or a self-managed server (tech-stack decision 99): observe by
polling, project state back. Parallel to `orchestrator.github`."""

from orchestrator.gitlab.client import GitLabClient, GitLabError, quote_project
from orchestrator.gitlab.contents import GitLabContents
from orchestrator.gitlab.contract import GitLabContractOps
from orchestrator.gitlab.media import GitLabMedia
from orchestrator.gitlab.observer import GitLabStateSource, gitlab_views, list_issues
from orchestrator.gitlab.projector import GitLabProjector

__all__ = [
    "GitLabClient",
    "GitLabContents",
    "GitLabContractOps",
    "GitLabError",
    "GitLabMedia",
    "GitLabProjector",
    "GitLabStateSource",
    "gitlab_views",
    "list_issues",
    "quote_project",
]
