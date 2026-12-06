"""HTTP fakes of GitHub's and GitLab's issue APIs over one in-memory `IssueBook`.

The shipped trackers run their real clients against them: `github_client(book)` is a token-mode
`GitHubClient` and `gitlab_client(book)` a `GitLabClient`, each answering from `book` through an
`httpx.MockTransport`. A test seeds the book and reads back what the tracker wrote.

`GitLabApi` also serves the code endpoints the GitLab forge reads and writes, over the code a
`tests.reconcile_world.FakeGitHub` holds (`CodeState`), so a lane can keep its code on GitLab.
It runs the quick actions of an issue note as GitLab does, so a test can see a note change the
issue.
"""

from __future__ import annotations

import itertools
import json
import re
import zlib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Final, Protocol
from urllib.parse import quote, unquote

import httpx
from pydantic import SecretStr

from orchestrator.adapters.state import (
    BranchState,
    CheckRunState,
    CommentState,
    IssueState,
    Mergeability,
    PullRequestState,
    RepoPermission,
    ReviewState,
    ReviewVerdict,
)
from orchestrator.github.client import GitHubClient
from orchestrator.github.connection import GitHubConnection
from orchestrator.github.contents import TreeEntry
from orchestrator.gitlab.client import GitLabClient
from orchestrator.settings import GitLabSettings

__all__ = [
    "GITLAB_ORIGIN",
    "CodeState",
    "GitHubIssuesApi",
    "GitLabApi",
    "IssueBook",
    "github_client",
    "gitlab_client",
]

GITLAB_ORIGIN: Final = "https://gitlab.test"
_GITHUB_API: Final = "https://api.github.com"
_GITLAB_PREFIX: Final = "/api/v4/projects/"
#: When a ticket seeded without a time was opened.
_LONG_AGO: Final = datetime(2026, 1, 1, tzinfo=UTC)
#: Who opened a ticket or wrote a comment a test seeded without saying.
_PERSON: Final = "alice"
_ACCESS_LEVELS: Final[dict[RepoPermission, int]] = {
    "none": 0,
    "read": 10,
    "triage": 20,
    "write": 30,
    "maintain": 40,
    "admin": 50,
}


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None


@dataclass(eq=False)
class IssueBook:
    """One repository's issues, as a host's API keeps them. Keys are issue numbers as text."""

    repo: str = "acme/app"
    #: The login the connection's token acts as: who opens a ticket or posts a comment through
    #: the API.
    actor: str = "factory-bot"
    tickets: dict[str, IssueState] = field(default_factory=dict)
    comments: dict[str, list[CommentState]] = field(default_factory=dict)
    #: The label names defined on the repository.
    labels: set[str] = field(default_factory=set)
    #: Login -> user id: who can be assigned.
    members: dict[str, int] = field(default_factory=dict)
    #: Key -> who opened the issue, and when.
    opened: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    #: Key -> when the issue last changed through the API.
    updated: dict[str, datetime] = field(default_factory=dict)
    _ids: Iterator[int] = field(default_factory=lambda: itertools.count(1), init=False, repr=False)
    _others: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def add(
        self,
        title: str = "",
        body: str = "",
        *,
        key: str | None = None,
        labels: Iterable[str] = (),
        assignees: Iterable[str] = (),
        state: str = "open",
        author: str = _PERSON,
        at: datetime = _LONG_AGO,
    ) -> IssueState:
        """One issue as a person opened it: `key`, or the next number."""
        key = key or str(1 + max(map(int, self.tickets), default=0))
        ticket = IssueState(
            key=key,
            title=title,
            body=body,
            state=state,
            labels=frozenset(labels),
            assignees=tuple(assignees),
        )
        self.tickets[key] = ticket
        self.labels |= ticket.labels
        self.opened[key] = (author, at)
        self.updated[key] = at
        return ticket

    def comment(self, key: str, body: str, *, author: str = _PERSON) -> CommentState:
        comment = CommentState(
            author=author, body=body, created_at=_stamp(_now()), id=self.next_id()
        )
        self.comments.setdefault(key, []).append(comment)
        self.updated[key] = _now()
        return comment

    def change(self, key: str, **changes: Any) -> IssueState:
        ticket = replace(self.tickets[key], **changes)
        self.tickets[key] = ticket
        self.labels |= ticket.labels
        self.updated[key] = _now()
        return ticket

    def next_id(self) -> int:
        return next(self._ids)

    def opener(self, key: str) -> tuple[str, datetime]:
        """Who opened `key`, and when; a ticket a test set in `tickets` itself was a person's,
        long ago."""
        return self.opened.get(key, (_PERSON, _LONG_AGO))

    def changed_at(self, key: str) -> datetime:
        return self.updated.get(key, self.opener(key)[1])

    def user_id(self, login: str) -> int:
        if login in self.members:
            return self.members[login]
        return self._others.setdefault(login, 100_000 + len(self._others))

    def login_of(self, user_id: object) -> str | None:
        return next((login for login, n in self.members.items() if n == user_id), None)

    def assignable(self, logins: Iterable[str]) -> tuple[str, ...]:
        """Those of `logins` that can be assigned, as a host drops any other."""
        return tuple(dict.fromkeys(login for login in logins if login in self.members))


def _page(rows: Sequence[Any], params: httpx.QueryParams, *, per_page: int) -> list[Any]:
    size = int(params.get("per_page", per_page))
    start = (int(params.get("page", 1)) - 1) * size
    return list(rows[start : start + size])


def _body(request: httpx.Request) -> Any:
    return json.loads(request.content) if request.content else {}


def _label_names(raw: Any) -> frozenset[str]:
    """The labels a request body sets: a list of names or label objects, or GitLab's one
    comma-separated string."""
    items = raw.get("labels") if isinstance(raw, dict) else raw
    if isinstance(items, str):
        return frozenset(name for name in items.split(",") if name)
    names = (item.get("name") if isinstance(item, dict) else item for item in items or ())
    return frozenset(name for name in names if isinstance(name, str) and name)


def _wanted_labels(params: httpx.QueryParams) -> frozenset[str]:
    return frozenset(name for name in params.get("labels", "").split(",") if name)


# --- GitHub ---------------------------------------------------------------------------------


def _github_missing() -> httpx.Response:
    return httpx.Response(404, json={"message": "Not Found"})


def _github_user(book: IssueBook, login: str) -> dict[str, Any]:
    n = book.user_id(login)
    url = f"{_GITHUB_API}/users/{login}"
    return {
        "login": login,
        "id": n,
        "node_id": f"U_{n}",
        "avatar_url": "",
        "gravatar_id": "",
        "url": url,
        "html_url": f"https://github.com/{login}",
        "followers_url": url,
        "following_url": url,
        "gists_url": url,
        "starred_url": url,
        "subscriptions_url": url,
        "organizations_url": url,
        "repos_url": url,
        "events_url": url,
        "received_events_url": url,
        "type": "User",
        "site_admin": False,
    }


def _github_label(book: IssueBook, name: str) -> dict[str, Any]:
    n = zlib.crc32(name.encode())
    return {
        "id": n,
        "node_id": f"LA_{n}",
        "url": f"{_GITHUB_API}/repos/{book.repo}/labels/{quote(name, safe='')}",
        "name": name,
        "description": None,
        "color": "ededed",
        "default": False,
    }


def _github_issue(book: IssueBook, key: str) -> dict[str, Any]:
    issue = book.tickets[key]
    author, opened = book.opener(key)
    updated = book.changed_at(key)
    url = f"{_GITHUB_API}/repos/{book.repo}/issues/{key}"
    assignees = [_github_user(book, login) for login in issue.assignees]
    return {
        "id": int(key),
        "node_id": f"I_{key}",
        "url": url,
        "repository_url": f"{_GITHUB_API}/repos/{book.repo}",
        "labels_url": f"{url}/labels{{/name}}",
        "comments_url": f"{url}/comments",
        "events_url": f"{url}/events",
        "html_url": f"https://github.com/{book.repo}/issues/{key}",
        "number": int(key),
        "state": issue.state,
        "title": issue.title,
        "body": issue.body,
        "user": _github_user(book, author),
        "labels": [_github_label(book, name) for name in sorted(issue.labels)],
        "assignee": assignees[0] if assignees else None,
        "assignees": assignees,
        "milestone": None,
        "locked": False,
        "comments": len(book.comments.get(key, ())),
        "closed_at": _stamp(updated) if issue.state == "closed" else None,
        "created_at": _stamp(opened),
        "updated_at": _stamp(updated),
        "author_association": "NONE",
    }


def _github_comment(book: IssueBook, key: str, comment: CommentState) -> dict[str, Any]:
    url = f"{_GITHUB_API}/repos/{book.repo}/issues/comments/{comment.id}"
    return {
        "id": comment.id,
        "node_id": f"IC_{comment.id}",
        "url": url,
        "html_url": f"https://github.com/{book.repo}/issues/{key}#issuecomment-{comment.id}",
        "issue_url": f"{_GITHUB_API}/repos/{book.repo}/issues/{key}",
        "body": comment.body,
        "user": _github_user(book, comment.author),
        "created_at": comment.created_at,
        "updated_at": comment.created_at,
        "author_association": "NONE",
    }


@dataclass(eq=False)
class GitHubIssuesApi:
    """GitHub's REST issue endpoints over `book`, as an `httpx.MockTransport` handler. Another
    repository, another path or an issue the book does not hold is a 404."""

    book: IssueBook
    #: `(method, path)` of each request, in order.
    requests: list[tuple[str, str]] = field(default_factory=list)

    def client(self) -> GitHubClient:
        """A token-mode client acting as `book.actor`, answered by this API."""
        client = GitHubClient(
            GitHubConnection(
                mode="token",
                app_id="",
                private_key=None,
                token=SecretStr("ghp_book"),
                webhook_secret=None,
                bot_login=self.book.actor,
                installations={},
            )
        )
        client._transport = httpx.MockTransport(self)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
        return client

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        owner, _, rest = path.removeprefix("/repos/").partition("/")
        name, _, rest = rest.partition("/")
        repo = f"{owner}/{name}"
        if not path.startswith("/repos/") or repo.casefold() != self.book.repo.casefold():
            return _github_missing()
        params = request.url.params
        match (request.method, *rest.split("/")):
            case ("GET", "issues"):
                return httpx.Response(200, json=self._listing(params))
            case ("POST", "issues"):
                return self._open(_body(request))
            case ("GET", "issues", key) if key in self.book.tickets:
                return httpx.Response(200, json=_github_issue(self.book, key))
            case ("PATCH", "issues", key) if key in self.book.tickets:
                return self._update(key, _body(request))
            case ("GET", "issues", key, "comments") if key in self.book.tickets:
                rows = [_github_comment(self.book, key, c) for c in self.book.comments.get(key, ())]
                return httpx.Response(200, json=_page(rows, params, per_page=30))
            case ("POST", "issues", key, "comments") if key in self.book.tickets:
                made = self.book.comment(key, _body(request)["body"], author=self.book.actor)
                return httpx.Response(201, json=_github_comment(self.book, key, made))
            case ("PUT", "issues", key, "labels") if key in self.book.tickets:
                names = _label_names(_body(request))
                self.book.change(key, labels=names)
                return httpx.Response(
                    200, json=[_github_label(self.book, name) for name in sorted(names)]
                )
            case ("GET", "labels"):
                rows = [_github_label(self.book, name) for name in sorted(self.book.labels)]
                return httpx.Response(200, json=_page(rows, params, per_page=30))
            case ("POST", "labels"):
                label = _body(request)["name"]
                if label in self.book.labels:
                    return httpx.Response(422, json={"message": "Validation Failed"})
                self.book.labels.add(label)
                return httpx.Response(201, json=_github_label(self.book, label))
            case ("GET", "assignees", login):
                return httpx.Response(204) if login in self.book.members else _github_missing()
        return _github_missing()

    def _listing(self, params: httpx.QueryParams) -> list[dict[str, Any]]:
        state = params.get("state", "open")
        wanted = _wanted_labels(params)
        creator = params.get("creator")
        since = _time(params.get("since"))
        keys = sorted(self.book.tickets, key=int, reverse=params.get("direction") != "asc")
        rows = [
            _github_issue(self.book, key)
            for key in keys
            if state in ("all", self.book.tickets[key].state)
            and wanted <= self.book.tickets[key].labels
            and (creator is None or self.book.opener(key)[0].casefold() == creator.casefold())
            and (since is None or self.book.changed_at(key) >= since)
        ]
        return _page(rows, params, per_page=30)

    def _open(self, body: dict[str, Any]) -> httpx.Response:
        ticket = self.book.add(
            body.get("title", ""),
            body.get("body") or "",
            labels=_label_names(body),
            assignees=self.book.assignable(body.get("assignees") or ()),
            author=self.book.actor,
            at=_now(),
        )
        return httpx.Response(201, json=_github_issue(self.book, ticket.key))

    def _update(self, key: str, body: dict[str, Any]) -> httpx.Response:
        changes: dict[str, Any] = {}
        if "assignees" in body:
            changes["assignees"] = self.book.assignable(body["assignees"] or ())
        if "labels" in body:
            changes["labels"] = _label_names(body)
        for name in ("state", "title", "body"):
            if name in body:
                changes[name] = body[name]
        self.book.change(key, **changes)
        return httpx.Response(200, json=_github_issue(self.book, key))


def github_client(book: IssueBook) -> GitHubClient:
    return GitHubIssuesApi(book).client()


# --- GitLab ---------------------------------------------------------------------------------


class CodeState(Protocol):
    """The code a `FakeGitHub` holds, which `GitLabApi` serves as a GitLab project's."""

    branches: list[BranchState]
    pulls: list[PullRequestState]
    pr_comments: dict[int, list[CommentState]]
    pr_reviews: dict[int, list[ReviewState]]
    verdicts: dict[int, ReviewVerdict]
    merged_by: dict[int, str]
    permissions: dict[str, RepoPermission]
    check_runs_by_sha: dict[str, tuple[CheckRunState, ...]]
    trees: dict[str, tuple[TreeEntry, ...]]
    mergeability: Mergeability


def _gitlab_missing(what: str = "Not Found") -> httpx.Response:
    return httpx.Response(404, json={"message": f"404 {what}"})


def _gitlab_user(book: IssueBook, login: str, *, bot: bool = False) -> dict[str, Any]:
    return {
        "id": book.user_id(login),
        "username": login,
        "name": login,
        "user_type": "project_bot" if bot else "human",
    }


def _gitlab_issue(book: IssueBook, key: str) -> dict[str, Any]:
    issue = book.tickets[key]
    author, opened = book.opener(key)
    return {
        "id": 10_000 + int(key),
        "iid": int(key),
        "project_id": 1,
        "title": issue.title,
        "description": issue.body,
        "state": "opened" if issue.state == "open" else "closed",
        "labels": sorted(issue.labels),
        "assignees": [_gitlab_user(book, login) for login in issue.assignees],
        "author": _gitlab_user(book, author),
        "created_at": _stamp(opened),
        "updated_at": _stamp(book.changed_at(key)),
        "web_url": f"{GITLAB_ORIGIN}/{book.repo}/-/issues/{key}",
    }


def _gitlab_label(name: str) -> dict[str, Any]:
    return {"id": zlib.crc32(name.encode()), "name": name, "color": "#ededed", "description": None}


def _gitlab_note(book: IssueBook, comment: CommentState) -> dict[str, Any]:
    return {
        "id": comment.id,
        "body": comment.body,
        "author": _gitlab_user(book, comment.author, bot=comment.bot),
        "created_at": comment.created_at,
        "system": False,
    }


_DETAILED_MERGE_STATUS: Final = {
    Mergeability.CLEAN: "mergeable",
    Mergeability.CONFLICTING: "conflict",
    Mergeability.BEHIND: "need_rebase",
    Mergeability.UNKNOWN: "checking",
}


#: A line of a note that GitLab runs as a quick action, as the note's author: `/`, the command
#: and its argument, read here with any white space before the slash.
_QUICK_ACTION: Final = re.compile(r"[^\S\n]*/(\w+)(?: (.*?))?\s*")
_LABEL_ARGUMENT: Final = re.compile(r'~"([^"]+)"|~(\S+)')


def _pipeline_status(run: CheckRunState) -> str:
    if run.status == "queued":
        return "pending"
    if run.status == "in_progress":
        return "running"
    return {"success": "success", "failure": "failed"}.get(run.conclusion or "", "failed")


@dataclass(eq=False)
class GitLabApi:
    """GitLab's REST endpoints, as an `httpx.MockTransport` handler: the issue endpoints the
    GitLab tracker calls, over `book` at `book.repo`, and with `code` the endpoints the GitLab
    forge calls, at `code_repo`. Another project or another path is a 404."""

    book: IssueBook
    code: CodeState | None = None
    #: Where `code` lives; `book.repo` when None.
    code_repo: str | None = None
    #: Ref or sha -> path -> text, for the raw file endpoint: `FakeGitHub` keeps no file bodies.
    file_texts: dict[str, dict[str, str]] = field(default_factory=dict)
    #: `(method, path)` of each request, in order, the path as sent.
    requests: list[tuple[str, str]] = field(default_factory=list)
    #: `(merge request, sha)` for each merge it took.
    merges: list[tuple[int, str | None]] = field(default_factory=list)
    #: The body of each issue note as it was sent, before its quick actions ran.
    notes_sent: list[str] = field(default_factory=list)

    def client(self) -> GitLabClient:
        """A client acting as `book.actor`, answered by this API."""
        settings = GitLabSettings(
            base_url=GITLAB_ORIGIN, token=SecretStr("glpat-book"), bot_login=self.book.actor
        )
        client = GitLabClient(settings)
        client._http = httpx.AsyncClient(  # pyright: ignore[reportPrivateUsage]
            base_url=settings.api_url, transport=httpx.MockTransport(self)
        )
        return client

    def __call__(self, request: httpx.Request) -> httpx.Response:
        # The raw path: a project and a file path arrive with their slashes encoded.
        path = request.url.raw_path.split(b"?", 1)[0].decode()
        self.requests.append((request.method, path))
        if not path.startswith(_GITLAB_PREFIX):
            return _gitlab_missing()
        project, *rest = (unquote(part) for part in path.removeprefix(_GITLAB_PREFIX).split("/"))
        route = (request.method, *rest)
        params = request.url.params
        on_issues = project.casefold() == self.book.repo.casefold()
        code = self.code
        if code is not None and project.casefold() != (self.code_repo or self.book.repo).casefold():
            code = None
        if not on_issues and code is None:
            return _gitlab_missing("Project Not Found")
        if route == ("GET",):
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "path_with_namespace": project,
                    "default_branch": "main",
                    "web_url": f"{GITLAB_ORIGIN}/{project}",
                },
            )
        if route == ("GET", "members", "all"):
            return httpx.Response(200, json=self._members(params, on_issues, code))
        answer = self._issues(route, params, request) if on_issues else None
        if answer is None and code is not None:
            answer = self._code(code, route, params, request)
        return answer if answer is not None else _gitlab_missing()

    def _members(
        self, params: httpx.QueryParams, on_issues: bool, code: CodeState | None
    ) -> list[dict[str, Any]]:
        levels: dict[str, int] = {}
        if on_issues:
            levels.update(dict.fromkeys(self.book.members, 30))
        for login, permission in (code.permissions if code is not None else {}).items():
            levels[login] = max(levels.get(login, 0), _ACCESS_LEVELS[permission])
        query = params.get("query", "").casefold()
        rows = [
            {"id": self.book.user_id(login), "username": login, "access_level": level}
            for login, level in levels.items()
            if query in login.casefold() and level > 0
        ]
        return _page(rows, params, per_page=20)

    def _issues(
        self, route: tuple[str, ...], params: httpx.QueryParams, request: httpx.Request
    ) -> httpx.Response | None:
        book = self.book
        match route:
            case ("GET", "issues"):
                return httpx.Response(200, json=self._listing(params))
            case ("POST", "issues"):
                body = _body(request)
                ticket = book.add(
                    body.get("title", ""),
                    body.get("description") or "",
                    labels=_label_names(body),
                    assignees=self._logins(body.get("assignee_ids") or ()),
                    author=book.actor,
                    at=_now(),
                )
                return httpx.Response(201, json=_gitlab_issue(book, ticket.key))
            case ("GET", "issues", key) if key in book.tickets:
                return httpx.Response(200, json=_gitlab_issue(book, key))
            case ("PUT", "issues", key) if key in book.tickets:
                self._update(key, _body(request))
                return httpx.Response(200, json=_gitlab_issue(book, key))
            case ("GET", "issues", key, "notes") if key in book.tickets:
                rows = [_gitlab_note(book, comment) for comment in book.comments.get(key, ())]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("POST", "issues", key, "notes") if key in book.tickets:
                sent = _body(request)["body"]
                self.notes_sent.append(sent)
                kept = self._run_quick_actions(key, sent)
                if not kept.strip():
                    return httpx.Response(202, json={"commands_changes": {}})
                made = book.comment(key, kept, author=book.actor)
                return httpx.Response(201, json=_gitlab_note(book, made))
            case ("GET", "labels"):
                rows = [_gitlab_label(name) for name in sorted(book.labels)]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("POST", "labels"):
                label = _body(request)["name"]
                if label in book.labels:
                    return httpx.Response(409, json={"message": "Label already exists"})
                book.labels.add(label)
                return httpx.Response(201, json=_gitlab_label(label))
        return None

    def _logins(self, ids: Iterable[object]) -> tuple[str, ...]:
        return tuple(login for n in ids if (login := self.book.login_of(n)) is not None)

    def _run_quick_actions(self, key: str, body: str) -> str:
        """Run each quick action of a note on `key`, and give what GitLab keeps of the note:
        the note less those lines, or the note as sent when it has none."""
        kept: list[str] = []
        ran = False
        for line in body.replace("\r", "").split("\n"):
            action = _QUICK_ACTION.fullmatch(line)
            if action is not None and self._quick_action(key, action[1].lower(), action[2] or ""):
                ran = True
            else:
                kept.append(line)
        return "\n".join(kept).rstrip() if ran else body

    def _quick_action(self, key: str, command: str, argument: str) -> bool:
        issue = self.book.tickets[key]
        labels = frozenset(quoted or bare for quoted, bare in _LABEL_ARGUMENT.findall(argument))
        users = self.book.assignable(re.findall(r"@(\S+)", argument))
        match command:
            case "close":
                self.book.change(key, state="closed")
            case "reopen":
                self.book.change(key, state="open")
            case "label":
                self.book.change(key, labels=issue.labels | labels)
            case "unlabel":
                self.book.change(key, labels=issue.labels - labels)
            case "assign":
                self.book.change(key, assignees=tuple(dict.fromkeys((*issue.assignees, *users))))
            case "unassign":
                self.book.change(key, assignees=())
            case _:
                return False
        return True

    def _listing(self, params: httpx.QueryParams) -> list[dict[str, Any]]:
        state = {"opened": "open", "closed": "closed"}.get(params.get("state", "all"), "all")
        wanted = _wanted_labels(params)
        author = params.get("author_username")
        after = _time(params.get("created_after"))
        keys = sorted(self.book.tickets, key=int, reverse=params.get("sort", "desc") != "asc")
        rows = [
            _gitlab_issue(self.book, key)
            for key in keys
            if state in ("all", self.book.tickets[key].state)
            and wanted <= self.book.tickets[key].labels
            and (author is None or self.book.opener(key)[0] == author)
            and (after is None or self.book.opener(key)[1] >= after)
        ]
        return _page(rows, params, per_page=20)

    def _update(self, key: str, body: dict[str, Any]) -> None:
        changes: dict[str, Any] = {}
        if "labels" in body:
            changes["labels"] = _label_names(body)
        if "assignee_ids" in body:
            changes["assignees"] = self._logins(body["assignee_ids"] or ())
        if "state_event" in body:
            changes["state"] = "closed" if body["state_event"] == "close" else "open"
        if "title" in body:
            changes["title"] = body["title"]
        if "description" in body:
            changes["body"] = body["description"]
        self.book.change(key, **changes)

    def _code(
        self,
        code: CodeState,
        route: tuple[str, ...],
        params: httpx.QueryParams,
        request: httpx.Request,
    ) -> httpx.Response | None:
        pulls = {str(pull.number): pull for pull in code.pulls}
        match route:
            case ("GET", "repository", "branches"):
                rows = [{"name": b.name, "commit": {"id": b.sha}} for b in code.branches]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("GET", "repository", "commits", sha, "statuses"):
                rows = [
                    {"name": run.name, "status": _pipeline_status(run)}
                    for run in code.check_runs_by_sha.get(sha, ())
                ]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("GET", "repository", "tree"):
                return httpx.Response(200, json=_page(_tree(code, params), params, per_page=20))
            case ("GET", "repository", "files", file, "raw"):
                ref = params.get("ref", "")
                texts = self.file_texts.get(ref) or self.file_texts.get(_sha_of(code, ref), {})
                text = texts.get(file)
                if text is None:
                    return _gitlab_missing("File Not Found")
                return httpx.Response(200, content=text.encode())
            case ("GET", "merge_requests"):
                state = params.get("state", "all")
                rows = [
                    self._merge_request(code, pull)
                    for pull in code.pulls
                    if state in ("all", _mr_state(pull))
                    and pull.base_ref == params.get("target_branch", pull.base_ref)
                ]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("GET", "merge_requests", number) if number in pulls:
                return httpx.Response(200, json=self._merge_request(code, pulls[number]))
            case ("GET", "merge_requests", number, "approvals") if number in pulls:
                # Every approval ever given: none is removed by a push, as on a project whose
                # "Remove all approvals when a commit is added" setting is off. The GitLab forge
                # reads each as an approval of the head it sees now, so a test that pushes after
                # an approval sees that approval on the new head too. The lane scenarios
                # (`test_reference_lanes.py`) approve the head they merge and push nothing after.
                approved = code.verdicts.get(int(number), ReviewVerdict()).approvals
                users = [{"user": _gitlab_user(self.book, login)} for login in approved]
                return httpx.Response(200, json={"approved_by": users})
            case ("GET", "merge_requests", number, "reviews") if number in pulls:
                rows = _reviews(self.book, code, int(number))
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("GET", "merge_requests", number, "notes") if number in pulls:
                notes = code.pr_comments.get(int(number), ())
                rows = [_gitlab_note(self.book, comment) for comment in notes]
                return httpx.Response(200, json=_page(rows, params, per_page=20))
            case ("POST", "merge_requests", number, "notes") if number in pulls:
                made = CommentState(
                    author=self.book.actor,
                    body=_body(request)["body"],
                    created_at=_stamp(_now()),
                    id=self.book.next_id(),
                )
                code.pr_comments.setdefault(int(number), []).append(made)
                return httpx.Response(201, json=_gitlab_note(self.book, made))
            case ("PUT", "merge_requests", number, "merge") if number in pulls:
                return self._merge(code, pulls[number], _body(request).get("sha"))
        return None

    def _merge_request(self, code: CodeState, pull: PullRequestState) -> dict[str, Any]:
        merger = code.merged_by.get(pull.number)
        merge_user = _gitlab_user(self.book, merger) if merger else None
        return {
            "iid": pull.number,
            "state": _mr_state(pull),
            "source_branch": pull.head_ref,
            "target_branch": pull.base_ref,
            "sha": pull.head_sha,
            "web_url": pull.url,
            "merged_at": _stamp(_LONG_AGO) if pull.merged else None,
            "merge_commit_sha": f"merged-{pull.head_sha}" if pull.merged else None,
            "merge_user": merge_user,
            "merged_by": merge_user,
            "detailed_merge_status": _DETAILED_MERGE_STATUS[code.mergeability],
            "has_conflicts": code.mergeability is Mergeability.CONFLICTING,
        }

    def _merge(self, code: CodeState, pull: PullRequestState, sha: object) -> httpx.Response:
        """GitLab's merge: refused when the request is not open or is in conflict. Its pipeline
        is not consulted, as on a project that does not require one to succeed."""
        if pull.state != "open" or code.mergeability is Mergeability.CONFLICTING:
            return httpx.Response(405, json={"message": "405 Method Not Allowed"})
        if sha is not None and sha != pull.head_sha:
            return httpx.Response(
                409, json={"message": "SHA does not match HEAD of source branch"}
            )
        merged = replace(pull, state="closed", merged=True)
        code.pulls = [merged if p.number == pull.number else p for p in code.pulls]
        code.merged_by[pull.number] = self.book.actor
        self.merges.append((pull.number, sha if isinstance(sha, str) else None))
        return httpx.Response(200, json=self._merge_request(code, merged))


def _mr_state(pull: PullRequestState) -> str:
    if pull.merged:
        return "merged"
    return "opened" if pull.state == "open" else "closed"


def _sha_of(code: CodeState, ref: str) -> str:
    return next((branch.sha for branch in code.branches if branch.name == ref), ref)


def _tree(code: CodeState, params: httpx.QueryParams) -> list[dict[str, Any]]:
    """The tree at `ref` under `path`: every blob when recursive, else its direct entries. An
    unknown ref is empty, as `FakeGitHub.tree` answers it."""
    root = params.get("path", "").strip("/")
    prefix = f"{root}/" if root else ""
    recursive = params.get("recursive", "").casefold() == "true"
    rows: list[dict[str, Any]] = []
    folders: set[str] = set()
    for entry in code.trees.get(_sha_of(code, params.get("ref", "")), ()):
        if not entry.path.startswith(prefix):
            continue
        inside = entry.path.removeprefix(prefix)
        if recursive or "/" not in inside:
            name = inside.rpartition("/")[2]
            rows.append({"id": entry.sha, "name": name, "type": "blob", "path": entry.path})
        elif (folder := inside.partition("/")[0]) not in folders:
            folders.add(folder)
            rows.append({"id": "", "name": folder, "type": "tree", "path": prefix + folder})
    return rows


def _reviews(book: IssueBook, code: CodeState, number: int) -> list[dict[str, Any]]:
    """Every review on the merge request, each login's latest decision as its verdict says. A
    verdict seeded without its review still answers, as its own row."""
    verdict = code.verdicts.get(number, ReviewVerdict())
    decided = {
        **dict.fromkeys(verdict.changes_requested, "requested_changes"),
        **dict.fromkeys(verdict.approvals, "approved"),
    }
    rows: list[dict[str, Any]] = []
    answered: set[str] = set()
    for review in code.pr_reviews.get(number, ()):
        event = "commented"
        if review.author in decided and verdict.review_ids.get(review.author) == review.id:
            event = decided[review.author]
            answered.add(review.author)
        rows.append(_review_row(book, verdict, review.author, event, review))
    for login, event in decided.items():
        if login not in answered:
            rows.append(_review_row(book, verdict, login, event, None))
    return rows


def _review_row(
    book: IssueBook,
    verdict: ReviewVerdict,
    login: str,
    event: str,
    review: ReviewState | None,
) -> dict[str, Any]:
    decided = event != "commented"
    return {
        "id": review.id if review is not None else verdict.review_ids.get(login),
        "author": _gitlab_user(
            book, login, bot=review.bot if review is not None else login in verdict.bots
        ),
        "event": event,
        "body": review.body if review is not None else "",
        "created_at": review.created_at if review is not None else _stamp(_LONG_AGO),
        "commit_id": verdict.commits.get(login) if decided else None,
    }


def gitlab_client(book: IssueBook) -> GitLabClient:
    return GitLabApi(book).client()
