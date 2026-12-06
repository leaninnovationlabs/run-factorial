"""Jira Data Center issue keys: `ABC-12`, a project key, a dash and the issue's number.

A project key is a capital letter and 1 to 254 more capitals, digits or underscores: Jira's own
default is capitals alone and at most ten, but an administrator can widen both the pattern and
the length, so the grammar takes the widest key Jira stores. The number has no leading zero and at
most twelve digits. A key is read exactly as Jira writes it, so a branch or a reference in another
case names nothing. A key belongs to a ticket source only when its project key is the source's
whole reference: `ABCD-1` is not an issue of `ABC`. A pull request names the key without closing
it, since a merge closes no Jira issue.
"""

from __future__ import annotations

import re
from typing import Final

from orchestrator.adapters.keys import KeyGrammar, PrReference

__all__ = ["JIRA_KEYS", "JiraKeys", "normalize_project_key"]

_PROJECT: Final = r"[A-Z][A-Z0-9_]{1,254}"
_NUMBER: Final = r"[1-9][0-9]{0,11}"
_PROJECT_KEY: Final = re.compile(_PROJECT)
_KEY: Final = re.compile(f"{_PROJECT}-{_NUMBER}")
_BRANCH: Final = re.compile(f"[^/]+/({_PROJECT}-{_NUMBER})(?:-.*)?", re.DOTALL)


class JiraKeys:
    def parse(self, text: str) -> str | None:
        return text if _KEY.fullmatch(text) else None

    def in_branch(self, branch: str) -> str | None:
        found = _BRANCH.fullmatch(branch)
        return found.group(1) if found else None

    def in_source(self, key: str, ref: str) -> bool:
        return key.rpartition("-")[0] == ref

    def display(self, key: str) -> str:
        return key

    def pr_reference(self, key: str) -> PrReference:
        return PrReference(f"[{key}]", None)


JIRA_KEYS: Final[KeyGrammar] = JiraKeys()


def normalize_project_key(ref: str) -> str:
    """A ticket source's reference as Jira writes it: the project key in capitals."""
    written = ref.strip().upper()
    if not _PROJECT_KEY.fullmatch(written):
        raise ValueError(f"{ref!r} is not a Jira project key such as ABC")
    return written
