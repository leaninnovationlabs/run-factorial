"""The gate card's CI and review lines (`api/gate_pull.gate_review_state`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from orchestrator.adapters.state import CheckRunState, PullRequestState, ReviewVerdict
from orchestrator.api.gate_pull import _ci_state, gate_review_state


def _run(status: str, conclusion: str | None = None) -> CheckRunState:
    return CheckRunState(name="ci", status=status, conclusion=conclusion)


@pytest.mark.parametrize(
    ("runs", "state"),
    [
        ([], "none"),
        ([_run("in_progress")], "pending"),
        ([_run("completed", "success"), _run("completed", "success")], "passing"),
        ([_run("completed", "success"), _run("completed", "failure")], "failing"),
        ([_run("completed", "failure"), _run("in_progress")], "failing"),
        ([_run("completed", "skipped")], "failing"),
    ],
)
def test_ci_state(runs: list[CheckRunState], state: str) -> None:
    assert _ci_state(runs) == state


class _Source:
    async def check_runs(self, sha: str) -> list[CheckRunState]:
        return [_run("completed", "success")]

    async def pr_review_verdict(self, number: int) -> ReviewVerdict:
        return ReviewVerdict(
            approvals=("alice", "bob"),
            commits={"alice": "old", "bob": "head"},
        )


async def test_an_approval_of_an_earlier_commit_is_not_listed() -> None:
    pull = PullRequestState(
        number=1,
        head_ref="build/1",
        base_ref="main",
        head_sha="head",
        state="open",
        merged=False,
        url="https://example/pull/1",
    )
    state = await gate_review_state(
        cast(Any, _Source()), cast(Any, SimpleNamespace(id=1)), pull
    )
    assert state.approved_by == ("bob",)
    assert state.ci == "passing"
