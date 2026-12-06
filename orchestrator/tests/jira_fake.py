"""A Jira Data Center site over `httpx.MockTransport`, for the Jira adapter's tests.

It answers the REST v2 requests the adapter sends, in the shapes Jira Data Center gives, and
nothing else: any other request is a 400 `fake: unsupported`, so a request the adapter changes
fails loudly instead of passing against a guess. The site lives at `base`, which may carry a
context path (`https://acme.example/jira`); a request outside it is unsupported. Every answer
needs `Authorization: Bearer <a token in tokens>`; a wrong one is a 401 whose body is an HTML page
that quotes the token the fake expects, so a test can prove the client never repeats a body.

Text fields (a description, a comment's body) are wiki markup strings, and a person is
`{"name", "key", "displayName"}`, named by username. Times are Jira's own shape. A seeded time
has milliseconds (`2026-01-01T10:00:00.000+0000`), as Jira writes them; a time the fake stamps
itself, on a create or a comment, has microseconds, so that a create and the `since` taken just
before it never share a stamp. An issue the API opens has `me` (the token's owner, `BOT` unless a
test changes it) as its creator, and a comment the API posts has `me` as its author. `calls` keeps
`(method, path)` for each request, the path without the base's own path, so a test can say that
nothing was asked.
"""

from __future__ import annotations

import itertools
import json
import re
import weakref
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit

import httpx
import pytest

__all__ = [
    "BOT",
    "JIRA_BASE",
    "JIRA_TOKEN",
    "FakeIssue",
    "JiraSite",
    "jira_time",
    "self_signed_ca",
    "serve",
    "wiki_text",
]

JIRA_BASE: Final = "https://jira.acme.example"
JIRA_TOKEN: Final = "pat-acme-1"
#: The username the token belongs to: what `/myself` answers, and who the API acts as.
BOT: Final = "factorial-bot"

_API: Final = "/rest/api/2"
_ATTACHMENTS: Final = "/secure/attachment"
_SEEDED: Final = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
_PERMISSIONS: Final = frozenset(
    {
        "BROWSE_PROJECTS",
        "CREATE_ISSUES",
        "EDIT_ISSUES",
        "ASSIGN_ISSUES",
        "TRANSITION_ISSUES",
        "ADD_COMMENTS",
    }
)
#: The deprecated names Data Center still lists beside the current ones.
_DEPRECATED: Final = {"BROWSE": "BROWSE_PROJECTS", "CREATE_ISSUE": "CREATE_ISSUES"}
_PROJECT: Final = r"(?P<project>[A-Z][A-Z0-9_]{1,254})"
_OPEN_JQL: Final = re.compile(
    rf'project = "{_PROJECT}" AND statusCategory != Done ORDER BY created ASC, key ASC'
)
_LABELS_JQL: Final = re.compile(
    rf'project = "{_PROJECT}" AND labels is not EMPTY ORDER BY updated DESC'
)
_MARKED_JQL: Final = re.compile(
    rf'project = "{_PROJECT}" AND creator = "(?P<creator>[^"\\]+)" '
    r'AND created >= "(?P<since>[0-9]{4}-[0-9]{2}-[0-9]{2})" ORDER BY created ASC, key ASC'
)
_KEY: Final = re.compile(r"(?P<project>[A-Z][A-Z0-9_]{1,254})-(?P<number>[1-9][0-9]*)")
_UNAUTHORIZED: Final = (
    "<html><head><title>Unauthorized (401)</title></head>"
    f"<body>Unauthorized {JIRA_TOKEN}</body></html>"
)


def jira_time(at: datetime, *, micro: bool = False) -> str:
    """`at` as Jira writes it: milliseconds and a `+0000` offset; microseconds when `micro`."""
    fraction = f"{at.microsecond:06d}" if micro else f"{at.microsecond // 1000:03d}"
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + fraction + "+0000"


def _parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%f%z")


def wiki_text(*paragraphs: str) -> str:
    """Plain paragraphs as wiki markup, for seeding. It shares nothing with the adapter's
    converter, so a test does not grade the converter against itself."""
    return "\n\n".join(text for text in paragraphs if text)


#: Status name -> its category. A workflow's statuses, as a fresh Jira project has them.
_STATUSES: Final = {"To Do": "new", "In Progress": "indeterminate", "Done": "done"}


def _transition(tid: str, name: str, to: str, *, resolution: bool = False) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if resolution:
        fields["resolution"] = {
            "required": True,
            "name": "Resolution",
            "allowedValues": [{"id": "10000", "name": "Done"}, {"id": "10001", "name": "Won't Do"}],
        }
    return {
        "id": tid,
        "name": name,
        "to": {"name": to, "statusCategory": {"key": _STATUSES.get(to, "indeterminate")}},
        "fields": fields,
    }


def default_workflow() -> dict[str, list[dict[str, Any]]]:
    """Status -> the transitions available from it: start, finish (which asks for a
    resolution), and reopen."""
    return {
        "To Do": [
            _transition("11", "Start", "In Progress"),
            _transition("31", "Finish", "Done", resolution=True),
        ],
        "In Progress": [_transition("31", "Finish", "Done", resolution=True)],
        "Done": [_transition("41", "Reopen", "To Do")],
    }


@dataclass
class FakeIssue:
    key: str
    id: str
    summary: str
    description: str | None
    labels: list[str]
    assignee: str | None
    status: str
    category: str
    creator: str
    created: str
    updated: str
    resolution: str | None = None


@dataclass
class JiraSite:
    """One Jira Data Center site. A test seeds it as a person on the site would, and reads back
    what the adapter wrote."""

    projects: set[str] = field(default_factory=lambda: {"ABC"})
    #: Where the site answers: an origin, and any context path.
    base: str = JIRA_BASE
    #: Username -> display name: who an issue can be assigned to.
    users: dict[str, str] = field(
        default_factory=lambda: {"alice": "Alice Example", "bob": "Bob Example"}
    )
    #: Who the token belongs to: `/myself`, and the author of everything the API writes.
    me: str = BOT
    #: What `/serverInfo` says the site is.
    deployment: str = "Server"
    issues: dict[str, FakeIssue] = field(default_factory=dict)
    #: Key -> its comments, as Jira returns them (`properties` kept as posted).
    comments: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Status name -> the transitions available from it.
    transitions: dict[str, list[dict[str, Any]]] = field(default_factory=default_workflow)
    #: Key -> its attachments, as Jira lists them on an issue.
    attachments: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: `(method, path)` of each request, the path without the base's own path.
    calls: list[tuple[str, str]] = field(default_factory=list)
    #: An old key -> the key its issue has now.
    moved: dict[str, str] = field(default_factory=dict)
    #: Issue type names the projects offer for an issue, and for a sub-task.
    issue_types: dict[str, str] = field(default_factory=lambda: {"Task": "10001", "Bug": "10002"})
    subtask_types: dict[str, str] = field(default_factory=lambda: {"Sub-task": "10003"})
    #: The permissions the account holds on every project.
    permissions: set[str] = field(default_factory=lambda: set(_PERMISSIONS))
    #: Attachment id -> its bytes and content type.
    contents: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    #: The personal access tokens the site accepts.
    tokens: set[str] = field(default_factory=lambda: {JIRA_TOKEN})
    _throttle: list[int | None] = field(default_factory=list, init=False, repr=False)
    _revoked: bool = field(default=False, init=False, repr=False)
    _ids: Iterator[int] = field(default_factory=lambda: itertools.count(10001), init=False)

    # --- seeding, as a person on the site -----------------------------------------------------

    def add(
        self,
        key: str,
        *,
        title: str,
        body: str | None = None,
        labels: set[str] | frozenset[str] = frozenset(),
        assignee: str | None = None,
        status_category: str = "new",
        creator: str = "alice",
        created: datetime = _SEEDED,
    ) -> FakeIssue:
        status = next(name for name, cat in _STATUSES.items() if cat == status_category)
        issue = FakeIssue(
            key=key,
            id=str(next(self._ids)),
            summary=title,
            description=body,
            labels=sorted(labels),
            assignee=assignee,
            status=status,
            category=status_category,
            creator=creator,
            created=jira_time(created),
            updated=jira_time(created),
        )
        self.issues[key] = issue
        return issue

    def comment(
        self, key: str, body: str, *, author: str, created: datetime = _SEEDED
    ) -> dict[str, Any]:
        comment = {
            "id": str(next(self._ids)),
            "author": self._person(author),
            "body": body,
            "created": jira_time(created),
            "properties": [],
        }
        self.comments.setdefault(key, []).append(comment)
        return comment

    def attach(
        self, key: str, filename: str, content: bytes, *, mime: str = "image/png"
    ) -> dict[str, Any]:
        attachment_id = str(next(self._ids))
        attachment = {
            "id": attachment_id,
            "filename": filename,
            "mimeType": mime,
            "size": len(content),
            "content": self.content_url(attachment_id, filename),
        }
        self.attachments.setdefault(key, []).append(attachment)
        self.contents[attachment_id] = (content, mime)
        return attachment

    def content_url(self, attachment_id: str, filename: str) -> str:
        return f"{self.base}{_ATTACHMENTS}/{attachment_id}/{quote(filename)}"

    def move(self, old: str, new: str) -> None:
        """Move `old` to `new`, as moving an issue to another project does. The old key still
        reads, as the issue under its new key."""
        issue = self.issues.pop(old)
        issue.key = new
        self.issues[new] = issue
        if old in self.comments:
            self.comments[new] = self.comments.pop(old)
        if old in self.attachments:
            self.attachments[new] = self.attachments.pop(old)
        self.moved[old] = new

    def throttle(self, seconds: int | None) -> None:
        """The next request answers 429, with `Retry-After: seconds` when given."""
        self._throttle.append(seconds)

    def revoke(self) -> None:
        """Every request from now on answers 401, as for a revoked token."""
        self._revoked = True

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    # --- the API -------------------------------------------------------------------------------

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        base = urlsplit(self.base)
        prefix = base.path.rstrip("/")
        path = url.path
        if f"{url.scheme}://{url.netloc.decode()}" != f"{base.scheme}://{base.netloc}":
            return _unsupported()
        if prefix and not path.startswith(f"{prefix}/"):
            return _unsupported()
        path = path.removeprefix(prefix)
        self.calls.append((request.method, path))
        if self._throttle:
            seconds = self._throttle.pop(0)
            headers = {} if seconds is None else {"Retry-After": str(seconds)}
            return httpx.Response(429, headers=headers, json={"errorMessages": ["Rate limited."]})
        if self._revoked or not self._authorized(request):
            return httpx.Response(401, text=_UNAUTHORIZED, headers={"Content-Type": "text/html"})
        try:
            if path.startswith(f"{_ATTACHMENTS}/"):
                return self._attachment_content(path.removeprefix(_ATTACHMENTS).strip("/"))
            if not path.startswith(f"{_API}/"):
                return _unsupported()
            return self._route(request, path.removeprefix(_API).strip("/").split("/"))
        except _Refused as refused:
            return refused.response

    def _authorized(self, request: httpx.Request) -> bool:
        given = request.headers.get("Authorization")
        return any(given == f"Bearer {token}" for token in self.tokens)

    def _route(self, request: httpx.Request, parts: list[str]) -> httpx.Response:
        method, params = request.method, request.url.params
        match (method, *parts):
            case ("GET", "serverInfo"):
                return httpx.Response(
                    200,
                    json={
                        "baseUrl": self.base,
                        "version": "11.3.12",
                        "versionNumbers": [11, 3, 12],
                        "deploymentType": self.deployment,
                    },
                )
            case ("GET", "myself"):
                return httpx.Response(200, json=self._person(self.me))
            case ("GET", "project", project):
                self._project(project)
                kinds = [
                    {"id": tid, "name": name, "subtask": False}
                    for name, tid in self.issue_types.items()
                ] + [
                    {"id": tid, "name": name, "subtask": True}
                    for name, tid in self.subtask_types.items()
                ]
                return httpx.Response(
                    200, json={"id": "10000", "key": project, "name": project, "issueTypes": kinds}
                )
            case ("GET", "mypermissions"):
                if set(params) != {"projectKey"}:
                    return _unsupported()
                self._project(params["projectKey"])
                listed = {
                    name: {"key": name, "havePermission": name in self.permissions}
                    for name in _PERMISSIONS
                }
                for old, new in _DEPRECATED.items():
                    listed[old] = {
                        "key": old,
                        "havePermission": new in self.permissions,
                        "deprecatedKey": True,
                    }
                return httpx.Response(200, json={"permissions": listed})
            case ("POST", "issue"):
                return self._create(_body(request))
            case ("GET", "issue", key):
                issue = self._issue(key)
                wanted = params.get("fields")
                return httpx.Response(200, json=self._issue_json(issue, wanted))
            case ("PUT", "issue", key):
                return self._edit(self._issue(key), _body(request))
            case ("PUT", "issue", key, "assignee"):
                return self._assign(self._issue(key), _body(request))
            case ("GET", "issue", key, "comment"):
                return self._comment_page(self._issue(key), params)
            case ("POST", "issue", key, "comment"):
                return self._post_comment(self._issue(key), _body(request))
            case ("GET", "issue", key, "transitions"):
                issue = self._issue(key)
                return httpx.Response(
                    200, json={"transitions": self.transitions.get(issue.status, [])}
                )
            case ("POST", "issue", key, "transitions"):
                return self._transition(self._issue(key), _body(request))
            case ("POST", "search"):
                return self._search(_body(request))
            case ("GET", "user", "assignable", "search"):
                self._project(params.get("project", ""))
                return httpx.Response(200, json=self._assignable(params))
            case ("GET", "user"):
                user = params.get("username")
                if user is None:
                    return _bad("The username query parameter was not provided")
                if user not in self.users and user != self.me:
                    return _missing(f"The user named '{user}' does not exist")
                return httpx.Response(200, json=self._person(user))
            case ("GET", "attachment", attachment_id):
                for listed in self.attachments.values():
                    for attachment in listed:
                        if attachment["id"] == attachment_id:
                            return httpx.Response(200, json=attachment)
                return _missing(f"The attachment with id '{attachment_id}' does not exist")
        return _unsupported()

    # --- reads ---------------------------------------------------------------------------------

    def _project(self, project: str) -> None:
        if project not in self.projects:
            raise _Refused(_missing(f"No project could be found with key '{project}'."))

    def _issue(self, key: str) -> FakeIssue:
        key = self.moved.get(key, key)
        issue = self.issues.get(key)
        if issue is None:
            raise _Refused(_missing("Issue Does Not Exist"))
        return issue

    def _person(self, user: str) -> dict[str, Any]:
        name = "Factorial" if user == BOT else self.users.get(user, user)
        key = "JIRAUSER10100" if user == BOT else f"JIRAUSER-{user}"
        return {"name": user, "key": key, "displayName": name, "active": True}

    def _issue_json(self, issue: FakeIssue, wanted: str | None) -> dict[str, Any]:
        everything = {
            "summary": issue.summary,
            "description": issue.description,
            "status": {
                "name": issue.status,
                "statusCategory": {"key": issue.category, "name": issue.category.title()},
            },
            "labels": list(issue.labels),
            "assignee": None if issue.assignee is None else self._person(issue.assignee),
            "attachment": list(self.attachments.get(issue.key, [])),
            "created": issue.created,
            "updated": issue.updated,
            "creator": self._person(issue.creator),
            "reporter": self._person(issue.creator),
            "resolution": None if issue.resolution is None else {"name": issue.resolution},
        }
        names = everything if wanted is None else [name for name in wanted.split(",") if name]
        return {
            "id": issue.id,
            "key": issue.key,
            "self": f"{self.base}{_API}/issue/{issue.id}",
            "fields": {name: everything[name] for name in names if name in everything},
        }

    def _comment_page(self, issue: FakeIssue, params: httpx.QueryParams) -> httpx.Response:
        if params.get("orderBy") not in (None, "created"):
            return _unsupported()
        start = int(params.get("startAt", "0"))
        size = min(int(params.get("maxResults", "50")), 100)
        every = self.comments.get(issue.key, [])
        page = [
            {key: value for key, value in comment.items() if key != "properties"}
            for comment in every[start : start + size]
        ]
        return httpx.Response(
            200,
            json={"startAt": start, "maxResults": size, "total": len(every), "comments": page},
        )

    def _assignable(self, params: httpx.QueryParams) -> list[dict[str, Any]]:
        query = params.get("username")
        if query is None:
            raise _Refused(_bad("The username query parameter was not provided"))
        size = min(int(params.get("maxResults", "50")), 1000)
        wanted = query.casefold()
        return [
            self._person(user)
            for user, name in sorted(self.users.items())
            if user.casefold().startswith(wanted) or name.casefold().startswith(wanted)
        ][:size]

    def _search(self, body: Mapping[str, Any]) -> httpx.Response:
        jql = body.get("jql")
        fields = body.get("fields")
        if set(body) - {"jql", "fields", "startAt", "maxResults"}:
            return _unsupported()
        if not isinstance(jql, str) or not isinstance(fields, list):
            return _bad("jql and fields are required.")
        start = int(body.get("startAt", 0))
        size = min(int(body.get("maxResults", 50)), 100)
        if (shape := _OPEN_JQL.fullmatch(jql)) is not None:
            found = [
                issue
                for issue in self.issues.values()
                if _project_of(issue.key) == shape["project"] and issue.category != "done"
            ]
            found.sort(key=lambda issue: (_parse_time(issue.created), _number(issue.key)))
        elif (shape := _LABELS_JQL.fullmatch(jql)) is not None:
            found = [
                issue
                for issue in self.issues.values()
                if _project_of(issue.key) == shape["project"] and issue.labels
            ]
            found.sort(key=lambda issue: _parse_time(issue.updated), reverse=True)
        elif (shape := _MARKED_JQL.fullmatch(jql)) is not None:
            since = datetime.strptime(shape["since"], "%Y-%m-%d").replace(tzinfo=UTC)
            found = [
                issue
                for issue in self.issues.values()
                if _project_of(issue.key) == shape["project"]
                and issue.creator == shape["creator"]
                and _parse_time(issue.created) >= since
            ]
            found.sort(key=lambda issue: (_parse_time(issue.created), _number(issue.key)))
        else:
            return _bad(f"fake: unsupported JQL {jql!r}")
        if shape["project"] not in self.projects:
            return _bad(f"The value '{shape['project']}' does not exist for the field 'project'.")
        page = found[start : start + size]
        return httpx.Response(
            200,
            json={
                "startAt": start,
                "maxResults": size,
                "total": len(found),
                "issues": [self._issue_json(issue, ",".join(fields)) for issue in page],
            },
        )

    def _attachment_content(self, rest: str) -> httpx.Response:
        attachment_id, _, name = rest.partition("/")
        for listed in self.attachments.values():
            for attachment in listed:
                if attachment["id"] == attachment_id and unquote(name) == attachment["filename"]:
                    content, mime = self.contents[attachment_id]
                    return httpx.Response(200, content=content, headers={"Content-Type": mime})
        return _missing("The attachment does not exist.")

    # --- writes --------------------------------------------------------------------------------

    def _labels(self, labels: object) -> list[str]:
        if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
            raise _Refused(_bad("labels must be a list of strings."))
        for label in labels:
            if " " in label or not label or len(label) > 255:
                raise _Refused(
                    httpx.Response(
                        400,
                        json={
                            "errorMessages": [],
                            "errors": {"labels": f"The label '{label}' contains spaces."},
                        },
                    )
                )
        return sorted(set(labels))

    def _create(self, body: Mapping[str, Any]) -> httpx.Response:
        fields = body.get("fields")
        if not isinstance(fields, dict):
            return _bad("fields is required.")
        project = (fields.get("project") or {}).get("key")
        self._project(str(project))
        if (fields.get("issuetype") or {}).get("id") not in self.issue_types.values():
            return httpx.Response(
                400, json={"errorMessages": [], "errors": {"issuetype": "Specify a valid type."}}
            )
        known = {"project", "issuetype", "summary", "description", "labels", "assignee"}
        if set(fields) - known:
            return _unsupported()
        description = fields.get("description")
        if description is not None and not isinstance(description, str):
            return _bad("description must be text.")
        assignee = (fields.get("assignee") or {}).get("name")
        if assignee is not None and assignee not in self.users:
            return _bad(f"User '{assignee}' cannot be assigned issues.")
        numbers = [_number(key) for key in self.issues if _project_of(key) == project]
        key = f"{project}-{max(numbers, default=0) + 1}"
        now = datetime.now(UTC)
        issue = self.add(
            key,
            title=str(fields.get("summary", "")),
            body=description,
            labels=frozenset(self._labels(fields.get("labels", []))),
            assignee=assignee,
            creator=self.me,
            created=now,
        )
        issue.created = issue.updated = jira_time(now, micro=True)
        return httpx.Response(
            201, json={"id": issue.id, "key": key, "self": f"{self.base}{_API}/issue/{issue.id}"}
        )

    def _edit(self, issue: FakeIssue, body: Mapping[str, Any]) -> httpx.Response:
        fields = body.get("fields")
        if not isinstance(fields, dict) or set(fields) != {"labels"} or set(body) != {"fields"}:
            return _unsupported()
        issue.labels = self._labels(fields["labels"])
        issue.updated = jira_time(datetime.now(UTC), micro=True)
        return httpx.Response(204)

    def _assign(self, issue: FakeIssue, body: Mapping[str, Any]) -> httpx.Response:
        if set(body) != {"name"}:
            return _bad("name is required.")
        user = body["name"]
        if user is not None and user not in self.users:
            return _bad(f"User '{user}' cannot be assigned issues.")
        issue.assignee = user
        return httpx.Response(204)

    def _post_comment(self, issue: FakeIssue, body: Mapping[str, Any]) -> httpx.Response:
        if not isinstance(body.get("body"), str) or set(body) - {"body", "properties"}:
            return _unsupported()
        comment = {
            "id": str(next(self._ids)),
            "author": self._person(self.me),
            "body": body["body"],
            "created": jira_time(datetime.now(UTC), micro=True),
            "properties": list(body.get("properties", [])),
        }
        self.comments.setdefault(issue.key, []).append(comment)
        shown = {key: value for key, value in comment.items() if key != "properties"}
        return httpx.Response(201, json=shown)

    def _transition(self, issue: FakeIssue, body: Mapping[str, Any]) -> httpx.Response:
        wanted = (body.get("transition") or {}).get("id")
        offered = {t["id"]: t for t in self.transitions.get(issue.status, [])}
        if wanted not in offered:
            return _bad(f"Transition id '{wanted}' is not valid for this issue.")
        chosen = offered[wanted]
        given = body.get("fields") or {}
        missing = [
            name
            for name, spec in chosen.get("fields", {}).items()
            if spec.get("required") and name not in given
        ]
        if missing:
            return httpx.Response(
                400,
                json={"errorMessages": [], "errors": {name: "is required." for name in missing}},
            )
        resolution = given.get("resolution")
        if resolution is not None:
            allowed = {value["name"] for value in chosen["fields"]["resolution"]["allowedValues"]}
            if resolution.get("name") not in allowed:
                return _bad("The resolution is not valid.")
            issue.resolution = resolution["name"]
        issue.status = chosen["to"]["name"]
        issue.category = chosen["to"]["statusCategory"]["key"]
        return httpx.Response(204)


class _Refused(Exception):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response


def _body(request: httpx.Request) -> dict[str, Any]:
    try:
        body = json.loads(request.content or b"null")
    except ValueError as exc:
        raise _Refused(_bad("The request body is not JSON.")) from exc
    if not isinstance(body, dict):
        raise _Refused(_bad("The request body must be a JSON object."))
    return body


def _project_of(key: str) -> str:
    return key.rsplit("-", 1)[0]


def _number(key: str) -> int:
    found = _KEY.fullmatch(key)
    return int(found["number"]) if found else 0


def _unsupported() -> httpx.Response:
    return httpx.Response(400, json={"errorMessages": ["fake: unsupported"], "errors": {}})


def _bad(message: str) -> httpx.Response:
    return httpx.Response(400, json={"errorMessages": [message], "errors": {}})


def _missing(message: str) -> httpx.Response:
    return httpx.Response(404, json={"errorMessages": [message], "errors": {}})


def serve(site: JiraSite, monkeypatch: pytest.MonkeyPatch) -> None:
    """`site` answers every Jira request for the rest of the test, and a site's address is
    checked without looking its name up: the fake's site has a name no resolver knows. The test
    gets its own client pool, since the pool shares one client among projects with one
    connection, and a client an earlier test built would still answer from that test's site.
    The adapter's modules are imported here, so the fake itself imports before they exist."""
    from orchestrator.forge.hosts import checked_base_url
    from orchestrator.jira import client as jira_client
    from orchestrator.jira import connection as jira_connection

    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    monkeypatch.setattr(jira_client, "_pools", weakref.WeakKeyDictionary())

    async def shape_only(raw: str, **kwargs: Any) -> str:
        return checked_base_url(raw, **kwargs)

    monkeypatch.setattr(jira_connection, "check_base_url", shape_only)


def self_signed_ca() -> str:
    """A fresh self-signed CA certificate as PEM, for a connection's pasted CA."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Acme Private CA")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now.replace(year=now.year + 1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM).decode()
