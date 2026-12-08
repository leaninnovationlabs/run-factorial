"""The dashboard's config commit, when the ticket source is GitLab."""

from __future__ import annotations

from orchestrator.forge.config_branch import ConfigBranchExists
from orchestrator.gitlab.files_commit import (
    _EMPTY_README,
    commit_config_files,
    seed_config_branch,
)


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []

    async def get(self, url: str, **params: object) -> dict[str, str]:
        self.calls.append(("GET", url, params))
        return {"id": "a" * 40}

    async def paginate(self, url: str, **params: object) -> list[object]:
        self.calls.append(("GET", url, params))
        return []

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: object = None,
        json: object = None,
    ) -> dict[str, object]:
        self.calls.append((method, path, json))
        return {"id": "b" * 40, "parent_ids": ["a" * 40]}


async def test_commit_config_files_writes_the_branch_and_records_the_sha() -> None:
    client = _Client()
    recorded: list[str] = []

    async def record(sha: str) -> None:
        recorded.append(sha)

    sha = await commit_config_files(
        client,  # type: ignore[arg-type]
        "group/app",
        "factorial",
        "a" * 40,
        {".factorial/processes/process-p.yaml": "name: p\n"},
        "Update the p process from the Factorial dashboard",
        record,
    )

    assert sha == "b" * 40
    assert recorded == ["b" * 40]
    commit = client.calls[-1][2]
    assert isinstance(commit, dict)
    assert commit["branch"] == "factorial"
    assert commit["actions"] == [
        {
            "action": "create",
            "file_path": ".factorial/processes/process-p.yaml",
            "content": "name: p\n",
        }
    ]


class _TreeClient(_Client):
    """A branch whose tree already holds `paths`."""

    def __init__(self, *paths: str) -> None:
        super().__init__()
        self.paths = paths

    async def paginate(self, url: str, **params: object) -> list[object]:
        self.calls.append(("GET", url, params))
        return [{"path": path, "type": "blob", "id": "f" * 40} for path in self.paths]


async def test_a_none_body_is_sent_as_a_delete_action() -> None:
    gone = ".factorial/mcp/tracker.yaml"
    client = _TreeClient(gone)

    await commit_config_files(
        client,  # type: ignore[arg-type]
        "group/app",
        "factorial",
        "a" * 40,
        {gone: None, ".factorial/mcp/never-there.yaml": None},
        "Update the p process from the Factorial dashboard",
        _noop,
    )

    commit = client.calls[-1][2]
    assert isinstance(commit, dict)
    assert commit["actions"] == [{"action": "delete", "file_path": gone}]


class _SeedClient:
    def __init__(self, *, trees: list[object] | None = None, exists: bool = False) -> None:
        self.trees = trees if trees is not None else [{"name": ".factorial", "type": "tree"}]
        self.exists = exists
        self.calls: list[tuple[str, str, object]] = []

    async def get(self, url: str, **params: object) -> object:
        self.calls.append(("GET", url, params))
        if url.endswith("/repository/branches/factorial"):
            if self.exists or any(call[0] == "POST" for call in self.calls[:-1]):
                return {"commit": {"id": "c" * 40}}
            from orchestrator.gitlab.client import GitLabError

            raise GitLabError("missing", status_code=404)
        if url.endswith("/projects/group%2Fapp"):
            return {"default_branch": "main"}
        if url.endswith("/repository/commits/main"):
            return {"id": "a" * 40}
        return {}

    async def paginate(self, url: str, **params: object) -> list[object]:
        self.calls.append(("GET", url, params))
        return list(self.trees)

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: object = None,
        json: object = None,
    ) -> object:
        self.calls.append((method, path, params or json))
        return {"id": "b" * 40}


async def test_seed_writes_a_readme_on_the_new_branch_though_main_has_config() -> None:
    client = _SeedClient()
    recorded: list[str] = []

    async def record(sha: str) -> None:
        recorded.append(sha)

    sha = await seed_config_branch(
        client,  # type: ignore[arg-type]
        "group/app",
        "factorial",
        ".factorial",
        record,
    )

    assert sha == "b" * 40
    assert recorded == ["b" * 40]
    create = next(call for call in client.calls if call[0] == "POST")
    assert isinstance(create[2], dict)
    assert create[2]["start_branch"] == "main"
    assert create[2]["branch"] == "factorial"
    assert create[2]["actions"] == [
        {"action": "create", "file_path": ".factorial/README.md", "content": _EMPTY_README}
    ]


async def test_seed_drops_the_inherited_config_so_the_branch_holds_only_the_readme() -> None:
    client = _SeedClient(
        trees=[
            {"path": ".factorial/README.md", "type": "blob"},
            {"path": ".factorial/processes", "type": "tree"},
            {"path": ".factorial/processes/process-p.yaml", "type": "blob"},
        ]
    )
    recorded: list[str] = []

    async def record(sha: str) -> None:
        recorded.append(sha)

    sha = await seed_config_branch(
        client,  # type: ignore[arg-type]
        "group/app",
        "factorial",
        ".factorial",
        record,
    )

    posts = [call for call in client.calls if call[0] == "POST"]
    assert len(posts) == 1
    assert posts[0][1] == "/projects/group%2Fapp/repository/commits"
    body = posts[0][2]
    assert isinstance(body, dict)
    assert body["branch"] == "factorial"
    assert body["start_branch"] == "main"
    actions = {(a["action"], a["file_path"]) for a in body["actions"]}
    assert actions == {
        ("update", ".factorial/README.md"),
        ("delete", ".factorial/processes/process-p.yaml"),
    }
    assert sha == "b" * 40
    assert recorded == ["b" * 40]


async def test_seed_refuses_an_existing_branch() -> None:
    client = _SeedClient(exists=True)
    try:
        await seed_config_branch(
            client,  # type: ignore[arg-type]
            "group/app",
            "factorial",
            ".factorial",
            _noop,
        )
    except ConfigBranchExists:
        return
    raise AssertionError("expected ConfigBranchExists")


async def _noop(sha: str) -> None:
    return None
