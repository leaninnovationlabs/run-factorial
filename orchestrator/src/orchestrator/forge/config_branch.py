"""The config branch as every code host reports it: its rules, and the two ways a write to it
can find the branch other than expected."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["ConfigBranchExists", "ConfigBranchMoved", "ConfigBranchRules"]


class ConfigBranchExists(Exception):
    """The branch a seed would create is already on the repo."""


class ConfigBranchMoved(Exception):
    """The branch no longer points at the commit a config commit was built on."""


@dataclass(frozen=True, slots=True)
class ConfigBranchRules:
    """The rules the code host applies to the config branch (GitLab maps its protected branches
    onto the same rule types), against the profile issue #248 needs: no deletion, no force-push,
    and nothing that stops the builder's own commits."""

    branch: str
    head_sha: str
    rule_types: frozenset[str]

    @property
    def blocking(self) -> tuple[str, ...]:
        """Rule types that refuse the App's direct `update_ref`, which has no bypass."""
        return tuple(sorted(self.rule_types & _BLOCKING_RULES))

    @property
    def unprotected(self) -> bool:
        return not {"non_fast_forward", "deletion"} <= self.rule_types

    def shortfalls(self) -> tuple[str, ...]:
        gaps: list[str] = []
        if blocking := self.blocking:
            verb = "stops" if len(blocking) == 1 else "stop"
            gaps.append(f"{', '.join(blocking)} {verb} the builder's commits")
        if "non_fast_forward" not in self.rule_types:
            gaps.append("force-push allowed")
        if "deletion" not in self.rule_types:
            gaps.append("deletion allowed")
        return tuple(gaps)


_BLOCKING_RULES: Final = frozenset(
    {
        "merge_queue",
        "pull_request",
        "required_deployments",
        "required_signatures",
        "required_status_checks",
        "update",
    }
)
