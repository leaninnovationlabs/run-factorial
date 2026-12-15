"""The read types every code host answers with: a repository's files, trees, merge provenance
and the comparison of two commits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "COMPARE_FILES_MAX",
    "ComparedCommit",
    "ComparedFile",
    "Comparison",
    "ContentsNotFound",
    "DirEntry",
    "MergeProvenance",
    "TreeEntry",
    "TreeTruncated",
    "repo_origin",
]


class ContentsNotFound(LookupError):
    """A path does not exist in the repo at that sha."""


class TreeTruncated(LookupError):
    """The repo's tree exceeded what one `git/trees` call returns, so the listing is partial.

    Raised rather than returned partial: a caller comparing two trees would read a truncated
    side as "these files are gone", which is the one wrong answer worse than no answer.
    """


@dataclass(frozen=True, slots=True)
class DirEntry:
    name: str
    path: str
    type: str  # "file" | "dir" | "symlink" | "submodule"
    #: Git's object id for the entry; a symlink's blob holds its target path.
    sha: str = ""


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One blob under a recursive listing, with the content sha that identifies it.

    `sha` is git's blob hash: two paths carry identical bytes exactly when it matches, which is
    what makes comparing a pinned tree against a branch's tree a comparison of shas rather than
    of file bodies.
    """

    path: str  # repo-relative
    sha: str
    #: Bytes, as the listing reports them; None where GitHub leaves it out.
    size: int | None = None


@dataclass(frozen=True, slots=True)
class MergeProvenance:
    """The merged pull request whose merge result is a commit, if one exists, and who merged it."""

    merged_pr: int | None
    merged_by: str | None
    merged_by_human: bool


@dataclass(frozen=True, slots=True)
class ComparedCommit:
    sha: str
    message: str
    #: Whatever the pusher's git config said: an agent sets it freely, so it is a claim.
    author_name: str | None
    authored_at: str | None


@dataclass(frozen=True, slots=True)
class ComparedFile:
    path: str
    status: str  # added | removed | modified | renamed | copied | changed | unchanged
    #: None where the forge sent no diff to count, as GitLab does for one too large to show.
    additions: int | None
    deletions: int | None
    previous_path: str | None = None
    #: The file's blob at the head commit; a removed file's is the blob it had.
    blob: str | None = None


#: The most files GitHub's compare lists. It says nothing when it stops there, so a comparison
#: that reaches this count may be missing files.
COMPARE_FILES_MAX: Final = 300


@dataclass(frozen=True, slots=True)
class Comparison:
    """`base...head`: `status` is "ahead" when head descends from base."""

    status: str
    total_commits: int
    commits: tuple[ComparedCommit, ...]
    files: tuple[ComparedFile, ...]

    @property
    def cut_off(self) -> bool:
        return len(self.files) >= COMPARE_FILES_MAX


def repo_origin(repo: str, path: str, sha: str) -> str:
    """The `owner/name@<sha7>:<path>` origin every layer uses in errors (config/loader.py)."""
    return f"{repo}@{sha[:7]}:{path}"
