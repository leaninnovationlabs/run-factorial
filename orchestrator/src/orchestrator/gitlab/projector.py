"""Write labels, comments and merge-request mutations to GitLab.

Label vocabulary is the same `factorial:` set the GitHub projector uses, so a process.yaml
does not change when the forge does.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Final, Literal

from orchestrator.adapters.merges import MergeRefused, refusal_message
from orchestrator.gitlab.client import GitLabClient, GitLabError, quote_project

__all__ = ["GitLabProjector"]


#: The merge endpoint's answers for "not now": not mergeable (405, 406), the head moved off
#: `sha` (409), or the request is invalid as it stands (422). Every other failure is
#: infrastructure.
_MERGE_REFUSALS: Final = frozenset({405, 406, 409, 422})

def _refusal_message(exc: GitLabError) -> str:
    try:
        body = json.loads(exc.body or "")
    except ValueError:
        body = None
    return refusal_message(exc.status_code, body)


class GitLabProjector:
    def __init__(self, client: GitLabClient, repo: str) -> None:
        self._client = client
        self._pid = quote_project(repo)

    async def set_labels(self, key: str, labels: Iterable[str]) -> None:
        await self._client.request(
            "PUT",
            f"/projects/{self._pid}/issues/{key}",
            json={"labels": ",".join(labels)},
        )

    async def set_assignees(self, key: str, users: Iterable[str]) -> None:
        usernames = [user for user in users if user]
        ids: list[int] = []
        for username in usernames:
            rows = await self._client.paginate(
                f"/projects/{self._pid}/members/all", query=username
            )
            member_id = next(
                (
                    row.get("id")
                    for row in rows
                    if isinstance(row, dict)
                    and str(row.get("username") or "").casefold() == username.casefold()
                    and isinstance(row.get("id"), int)
                ),
                None,
            )
            if isinstance(member_id, int):
                ids.append(member_id)
            else:
                raise GitLabError(
                    f"cannot assign issue {key}: {username!r} is not a project member"
                )
        await self._client.request(
            "PUT",
            f"/projects/{self._pid}/issues/{key}",
            json={"assignee_ids": ids},
        )

    async def comment(self, key: str, body: str) -> None:
        await self._client.request(
            "POST",
            f"/projects/{self._pid}/issues/{key}/notes",
            json={"body": body},
        )

    async def close(self, key: str) -> None:
        await self._client.request(
            "PUT",
            f"/projects/{self._pid}/issues/{key}",
            json={"state_event": "close"},
        )

    async def comment_pr(self, number: int, body: str) -> None:
        await self._client.request(
            "POST",
            f"/projects/{self._pid}/merge_requests/{number}/notes",
            json={"body": body},
        )

    async def merge_pr(
        self,
        number: int,
        *,
        merge_method: Literal["merge", "squash", "rebase"] = "squash",
        commit_title: str | None = None,
        sha: str | None = None,
    ) -> str:
        if merge_method == "rebase":
            await self._client.request(
                "PUT",
                f"/projects/{self._pid}/merge_requests/{number}/rebase",
            )
        payload: dict[str, object] = {"squash": merge_method == "squash"}
        if commit_title:
            key = "squash_commit_message" if merge_method == "squash" else "merge_commit_message"
            payload[key] = commit_title
        if sha:
            payload["sha"] = sha
        try:
            result = await self._client.request(
                "PUT",
                f"/projects/{self._pid}/merge_requests/{number}/merge",
                json=payload,
            )
        except GitLabError as exc:
            if exc.status_code not in _MERGE_REFUSALS:
                raise
            raise MergeRefused(exc.status_code, _refusal_message(exc)) from exc
        if isinstance(result, dict) and isinstance(result.get("merge_commit_sha"), str):
            return result["merge_commit_sha"]
        if isinstance(result, dict) and isinstance(result.get("sha"), str):
            return result["sha"]
        return sha or ""
