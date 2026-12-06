"""A repository path as people paste it, held to its code host's shape. GitHub's is owner/name;
GitLab's may nest groups, group/sub/name. The API checks a project's repository with these, and
GitHub's and GitLab's tracker entries a ticket source's reference."""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "GITHUB_REPO_PATTERN",
    "GITLAB_REPO_PATTERN",
    "github_source_ref",
    "gitlab_source_ref",
    "match_repo",
    "normalize_repo",
    "without_host",
]

GITHUB_REPO_PATTERN: Final = r"^[^/\s]+/[^/\s]+$"
GITLAB_REPO_PATTERN: Final = r"^[^/\s]+(?:/[^/\s]+)+$"


def match_repo(value: str, pattern: str, *, label: str) -> str:
    if re.fullmatch(pattern, value) is None:
        raise ValueError(f"{label} should match the pattern {pattern!r}.")
    return value


def normalize_repo(value: object) -> object:
    """`owner/name` from the shapes people actually paste: a clone URL, an SSH remote, a
    trailing `.git`. Normalized BEFORE the pattern check, because a `.git` that survives strands
    the project behind an App-access check that can never pass."""
    return _pasted(value) if isinstance(value, str) else value


def _pasted(value: str) -> str:
    text = value.strip()
    for prefix in ("https://github.com/", "http://github.com/", "git@github.com:"):
        text = text.removeprefix(prefix)
    return text.rstrip("/").removesuffix(".git")


def without_host(repo: str) -> str:
    """A GitLab path from a clone URL or SSH remote on any host. Applied only once the forge is
    known to be GitLab: on GitHub another host's path names someone else's repository."""
    if repo.startswith(("https://", "http://")):
        return urlsplit(repo).path.strip("/").removesuffix(".git")
    if repo.startswith("git@") and ":" in repo:
        return repo.split(":", 1)[1].strip("/").removesuffix(".git")
    return repo


def github_source_ref(ref: str) -> str:
    """The repository a GitHub ticket source reads issues from, owner/name."""
    return match_repo(_pasted(ref), GITHUB_REPO_PATTERN, label="external_ref")


def gitlab_source_ref(ref: str) -> str:
    """The project a GitLab ticket source reads issues from, taken from a URL on any host."""
    return match_repo(without_host(_pasted(ref)), GITLAB_REPO_PATTERN, label="external_ref")
