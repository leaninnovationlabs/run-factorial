"""Jira Data Center as a tracker: the port a project whose tickets are Jira issues reads and writes
them through.

An issue's text is wiki markup, read as Markdown (`jira.wiki`); an image in it reads as the
issue's attachment of the same file name, when exactly one has that name (`jira.media`). A
person is a username. A key is what Jira returns, so a moved issue reads under its new key, and
nothing here rewrites one. A project reference is a project key, and a username is checked
against `USERNAME`, before either goes into JQL.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from orchestrator.adapters.bindings import (
    MarkerUnconfirmed,
    MediaFactory,
    TrackerCheck,
    TrackerPerson,
    marker_line,
)
from orchestrator.adapters.display import TrackerDisplay
from orchestrator.adapters.keys import KeyGrammar
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.registry import HostFailure, TrackerEntry, UnknownHost, register_tracker
from orchestrator.adapters.state import CommentState, IssueState
from orchestrator.jira.client import JIRA_ACCESS_TOKEN, JIRA_WEBHOOK_SECRET, JiraClient, JiraError
from orchestrator.jira.connection import JIRA_SETTINGS, USERNAME, check_jira_bag, jira_connection
from orchestrator.jira.keys import JIRA_KEYS, normalize_project_key
from orchestrator.jira.media import JiraMedia, attachment_images, jira_media_refs
from orchestrator.jira.webhook import JiraWebhook
from orchestrator.jira.wiki import ImageUrl, markdown_to_wiki, normalized, wiki_to_markdown

__all__ = ["JiraTracker"]

log = logging.getLogger(__name__)

_FIELDS: Final = (
    "summary",
    "description",
    "status",
    "labels",
    "assignee",
    "attachment",
    "created",
    "creator",
)
_LABELS: Final = LabelRule(255, frozenset(" "), defined_on_use=True)
_PERMISSIONS: Final = (
    "BROWSE_PROJECTS",
    "CREATE_ISSUES",
    "EDIT_ISSUES",
    "ASSIGN_ISSUES",
    "TRANSITION_ISSUES",
    "ADD_COMMENTS",
)
_REVOKED: Final = (
    "Jira refused the personal access token. It may have expired: make a new one and save the "
    "Jira connection again."
)
_PAGE: Final = 100
_COMMENT_PAGES: Final = 50
_SEARCH_PAGES: Final = 100
_LABEL_PAGES: Final = 5
_MARKED_PAGES: Final = 5
#: JQL reads a date in the time zone of the token's user, so the search reaches a day back and
#: the read compares the exact time.
_JQL_SLACK: Final = timedelta(days=1)
_PEOPLE_FOUND: Final = 20
_ASSIGNABLE_FOUND: Final = 50
_NAMED_AT_ONCE: Final = 100
_OFFSET: Final = re.compile(r"([+-][0-9]{2})([0-9]{2})$")
_OLDEST_FIRST: Final = "ORDER BY created ASC, key ASC"
#: On a service project this keeps a comment out of the customer portal; elsewhere it is inert.
_INTERNAL: Final = ({"key": "sd.public.comment", "value": {"internal": True}},)


@dataclass(frozen=True, slots=True)
class JiraTracker:
    client: JiraClient
    kind: str = "jira"

    @property
    def bot_login(self) -> str:
        return self.client.settings.account

    @property
    def keys(self) -> KeyGrammar:
        return JIRA_KEYS

    @property
    def closes_on_merge(self) -> bool:
        return False

    @property
    def label_rule(self) -> LabelRule:
        return _TRACKER.labels

    @property
    def max_assignees(self) -> int | None:
        return _TRACKER.max_assignees

    @property
    def withheld_secrets(self) -> frozenset[str]:
        return _TRACKER.credentials

    async def check(self, ref: str) -> TrackerCheck:
        project = _project(ref)
        try:
            types = await self._issue_types(project)
            held = await self.client.get(
                "/rest/api/2/mypermissions", params={"projectKey": project}
            )
            me = await self.client.get("/rest/api/2/myself")
        except JiraError as exc:
            if exc.status == 401:
                return TrackerCheck("blocked", _REVOKED)
            if exc.status == 404:
                return TrackerCheck(
                    "blocked",
                    f"the Jira site has no project {project}, or the token's user cannot "
                    "browse it",
                )
            raise
        granted = _dict(_dict(held).get("permissions"))
        missing = [
            name for name in _PERMISSIONS if not _dict(granted.get(name)).get("havePermission")
        ]
        problems: list[str] = []
        if missing:
            problems.append(f"the token's user lacks {', '.join(missing)} in {project}")
        issue_type = self.client.settings.issue_type
        if _type_id(types, issue_type) is None:
            problems.append(f"no issue type named {issue_type} in {project}")
        name, account = _dict(me).get("name"), self.client.settings.account
        if name != account:
            problems.append(
                f"the token belongs to {name}, not {account}: save the Jira connection again"
            )
        if problems:
            return TrackerCheck("warn", "; ".join(problems))
        return TrackerCheck("ok", f"project {project} is reachable")

    def writes(self, ref: str) -> _JiraWrites:
        return _JiraWrites(self.client, _project(ref))

    def inert_comment(self, body: str) -> str:
        """`body` as Jira shows it once written. The writer makes no mention, macro or image, so
        a comment notifies nobody and runs nothing."""
        return normalized(body)

    def observe(self, ref: str, key: str) -> _JiraView:
        """A key of another project is the caller's mistake, refused before any read: a wake
        names any key it likes, and only `ref` decides which issues the project holds."""
        if not JIRA_KEYS.in_source(_key(key), _project(ref)):
            raise ValueError(f"{key!r} is not an issue key of {ref}")
        return _JiraView(self.client, key)

    async def ticket(self, ref: str, key: str) -> IssueState | None:
        if not JIRA_KEYS.in_source(_key(key), ref):
            return None
        try:
            return await self.observe(ref, key).issue()
        except JiraError as exc:
            if exc.status == 404:
                return None
            raise

    async def ticket_comments(self, ref: str, key: str) -> Sequence[CommentState]:
        return await self.observe(ref, key).issue_comments()

    def ticket_href(self, ref: str, key: str) -> str:
        return _display_at(self.client.settings.base_url).ticket_href(key)

    async def candidates(self, ref: str) -> Sequence[IssueState]:
        project = _project(ref)
        jql = f'project = "{project}" AND statusCategory != Done {_OLDEST_FIRST}'
        found: list[IssueState] = []
        start = 0
        for _ in range(_SEARCH_PAGES):
            issues, total = await self._search(jql, list(_FIELDS), start)
            found.extend(_issue_state(issue, self.client.settings.base_url) for issue in issues)
            start += len(issues)
            if not issues or total is None or start >= total:
                return found
        log.warning(
            "the open issues of Jira project %s stop at %d pages; later ones are not listed",
            project,
            _SEARCH_PAGES,
        )
        return found

    async def listed_ticket(
        self, ref: str, key: str, labels: Sequence[str], listings: Any | None
    ) -> IssueState | None:
        del ref, key, labels, listings
        return None

    def hold_until(self, ref: str) -> datetime | None:
        del ref
        return self.client.backoff_until()

    def is_delivery_author(self, login: str) -> bool:
        return login == self.bot_login

    def media(self, ref: str) -> MediaFactory:
        del ref
        return lambda _ref, _client=self.client: JiraMedia(_client)

    def media_refs(self, text: str) -> Sequence[Any]:
        return jira_media_refs(text, self.client.settings.base_url)

    async def labels(self, ref: str) -> frozenset[str]:
        """The labels the project's issues carry, most recently updated first: Data Center lists
        no labels of its own."""
        project = _project(ref)
        jql = f'project = "{project}" AND labels is not EMPTY ORDER BY updated DESC'
        names: set[str] = set()
        start = 0
        for _ in range(_LABEL_PAGES):
            issues, total = await self._search(jql, ["labels"], start)
            for issue in issues:
                labels = _list(_dict(_dict(issue).get("fields")).get("labels"))
                names.update(label for label in labels if isinstance(label, str))
            start += len(issues)
            if not issues or total is None or start >= total:
                break
        return frozenset(names)

    async def create_label(self, ref: str, name: str, colour: str, description: str) -> None:
        """Nothing to do: Jira defines a label when an issue first carries it."""
        del ref, name, colour, description

    async def assignable(self, ref: str, user: str) -> bool:
        try:
            found = await self._assignable(_project(ref), user, _ASSIGNABLE_FOUND)
        except JiraError as exc:
            if exc.status in (400, 404):
                return False
            raise
        return any(_dict(entry).get("name") == user for entry in found)

    async def find_people(self, ref: str, query: str) -> Sequence[TrackerPerson]:
        found = await self._assignable(_project(ref), query, _PEOPLE_FOUND)
        people = [_person(entry) for entry in found]
        return [person for person in people if person is not None][:_PEOPLE_FOUND]

    async def name_people(self, ref: str, ids: Sequence[str]) -> Mapping[str, str]:
        """Each username's display name, asked one user at a time, as Data Center has no bulk
        read; at most the first 100 usernames, and one Jira does not know is left out."""
        _project(ref)
        names: dict[str, str] = {}
        for user in list(dict.fromkeys(ids))[:_NAMED_AT_ONCE]:
            try:
                found = await self.client.get("/rest/api/2/user", params={"username": user})
            except JiraError as exc:
                if exc.status == 404:
                    continue
                raise
            person = _person(found)
            if person is not None and person.id == user:
                names[user] = person.name
        return names

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState:
        project = _project(ref)
        names = _allowed_labels(labels)
        fields: dict[str, Any] = {
            "project": {"key": project},
            "issuetype": {"id": await self._issue_type_id(project)},
            "summary": title,
            "description": markdown_to_wiki(body),
            "labels": names,
        }
        if assignees:
            fields["assignee"] = {"name": assignees[0]}
        made = _dict(await self.client.post("/rest/api/2/issue", {"fields": fields}))
        key = made.get("key")
        created = (
            await self.ticket(project, key)
            if isinstance(key, str) and JIRA_KEYS.parse(key) == key
            else None
        )
        if created is None:
            raise JiraError(404, f"the issue Jira opened in {project} does not read back")
        return created

    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        project = _project(ref)
        if not (USERNAME.fullmatch(creator) and creator.isprintable()):
            raise ValueError(f"{creator!r} is not a Jira username")
        floor = (since - _JQL_SLACK).astimezone(UTC).strftime("%Y-%m-%d")
        jql = (
            f'project = "{project}" AND creator = "{creator}" AND created >= "{floor}" '
            f"{_OLDEST_FIRST}"
        )
        line = marker_line(marker)
        start = 0
        for _ in range(_MARKED_PAGES):
            issues, total = await self._search(jql, list(_FIELDS), start)
            for raw in issues:
                created = _jira_time(_dict(_dict(raw).get("fields")).get("created"))
                if created is None or created < since:
                    continue
                issue = _issue_state(raw, self.client.settings.base_url)
                if _last_line(issue.body) == line:
                    return issue
            start += len(issues)
            if not issues or total is None or start >= total:
                return None
        raise MarkerUnconfirmed(
            f"the search of Jira project {project} for a marked issue stopped at "
            f"{_MARKED_PAGES} pages"
        )

    async def _search(
        self, jql: str, fields: list[str], start: int
    ) -> tuple[list[Any], int | None]:
        """One page of a search: its issues, and the total Jira counts, when it gives one."""
        page = _dict(
            await self.client.post(
                "/rest/api/2/search",
                {"jql": jql, "fields": fields, "startAt": start, "maxResults": _PAGE},
            )
        )
        total = page.get("total")
        return _list(page.get("issues")), total if isinstance(total, int) else None

    async def _assignable(self, project: str, username: str, most: int) -> list[Any]:
        return _list(
            await self.client.get(
                "/rest/api/2/user/assignable/search",
                params={"project": project, "username": username, "maxResults": most},
            )
        )

    async def _issue_type_id(self, project: str) -> str:
        cached = self.client.issue_type_ids.get(project)
        if cached is not None:
            return cached
        name = self.client.settings.issue_type
        found = _type_id(await self._issue_types(project), name)
        if found is None:
            raise JiraError(422, f"no issue type named {name} in {project}")
        self.client.issue_type_ids[project] = found
        return found

    async def _issue_types(self, project: str) -> Mapping[str, str]:
        """Each issue type's name in `project` -> its id, sub-task types left out."""
        read = _dict(await self.client.get(f"/rest/api/2/project/{project}"))
        names: dict[str, str] = {}
        for kind in _list(read.get("issueTypes")):
            entry = _dict(kind)
            name, number = entry.get("name"), entry.get("id")
            if entry.get("subtask") is False and isinstance(name, str) and isinstance(number, str):
                names[name] = number
        return names


@dataclass(slots=True)
class _JiraView:
    """One issue as one tick read it: the issue is read once, with the attachments its comments'
    images resolve against, and the comments once."""

    client: JiraClient
    key: str
    _raw: Mapping[str, Any] | None = field(default=None, init=False)
    _issue: IssueState | None = field(default=None, init=False)
    _comments: tuple[CommentState, ...] | None = field(default=None, init=False)

    async def issue(self) -> IssueState:
        if self._issue is None:
            self._issue = _issue_state(await self._read(), self.client.settings.base_url)
        return self._issue

    async def issue_comments(self) -> Sequence[CommentState]:
        if self._comments is None:
            fields = _dict((await self._read()).get("fields"))
            images = attachment_images(fields.get("attachment"), self.client.settings.base_url)
            self._comments = await self._read_comments(images)
        return self._comments

    def is_delivery_author(self, login: str) -> bool:
        return login == self.client.settings.account

    async def _read(self) -> Mapping[str, Any]:
        if self._raw is None:
            self._raw = _dict(
                await self.client.get(
                    f"/rest/api/2/issue/{self.key}", params={"fields": ",".join(_FIELDS)}
                )
            )
        return self._raw

    async def _read_comments(self, images: ImageUrl) -> tuple[CommentState, ...]:
        comments: list[CommentState] = []
        for _ in range(_COMMENT_PAGES):
            page = _dict(
                await self.client.get(
                    f"/rest/api/2/issue/{self.key}/comment",
                    params={"orderBy": "created", "startAt": len(comments), "maxResults": _PAGE},
                )
            )
            batch = _list(page.get("comments"))
            comments.extend(_comment(entry, images) for entry in batch)
            total = page.get("total")
            if not batch or not isinstance(total, int) or len(comments) >= total:
                return tuple(comments)
        log.warning(
            "the comments of Jira issue %s stop at %d pages; later ones are not read",
            self.key,
            _COMMENT_PAGES,
        )
        return tuple(comments)


@dataclass(frozen=True, slots=True)
class _JiraWrites:
    """Writes on the issues of project `ref`. A key outside it, as a moved issue's new key is, is
    refused before any call."""

    client: JiraClient
    ref: str

    async def set_labels(self, key: str, labels: Iterable[str]) -> None:
        path = self._issue(key)
        await self.client.put(path, {"fields": {"labels": _allowed_labels(labels)}})

    async def set_assignees(self, key: str, users: Iterable[str]) -> None:
        path = self._issue(key)
        await self.client.put(f"{path}/assignee", {"name": next(iter(users), None)})

    async def comment(self, key: str, body: str) -> None:
        path = self._issue(key)
        await self.client.post(
            f"{path}/comment", {"body": markdown_to_wiki(body), "properties": list(_INTERNAL)}
        )

    async def close(self, key: str) -> None:
        """Through a transition to a done status: the one `close_transition` names, else the
        first that asks for no field but a resolution. An issue already done is left as it is,
        as a person may have closed it since the tick read it."""
        path = self._issue(key)
        offered = await self.client.get(
            f"{path}/transitions", params={"expand": "transitions.fields"}
        )
        preferred = self.client.settings.close_transition
        chosen = _closing(_list(_dict(offered).get("transitions")), preferred)
        if chosen is None:
            read = await self.client.get(path, params={"fields": "status"})
            status = _dict(_dict(_dict(read).get("fields")).get("status"))
            if _dict(status.get("statusCategory")).get("key") == "done":
                return
            setting = repr(preferred) if preferred else "not set"
            raise JiraError(
                409,
                f"no transition leads from {status.get('name') or 'its status'} to a done status "
                f"without fields other than a resolution; close_transition is {setting}",
            )
        body: dict[str, Any] = {"transition": {"id": chosen.id}}
        if chosen.resolution is not None:
            body["fields"] = {"resolution": {"name": chosen.resolution}}
        await self.client.post(f"{path}/transitions", body)

    def _issue(self, key: str) -> str:
        if not JIRA_KEYS.in_source(_key(key), self.ref):
            raise ValueError(f"{key} is not an issue of Jira project {self.ref}")
        return f"/rest/api/2/issue/{key}"


@dataclass(frozen=True, slots=True)
class _Closing:
    id: str
    #: The resolution to set; None when the transition offers none.
    resolution: str | None


def _closing(transitions: Sequence[Any], preferred: str | None) -> _Closing | None:
    usable: list[tuple[str, _Closing]] = []
    for raw in transitions:
        entry = _dict(raw)
        target = _dict(_dict(entry.get("to")).get("statusCategory")).get("key")
        number = entry.get("id")
        if target != "done" or not isinstance(number, str | int):
            continue
        fields = _dict(entry.get("fields"))
        others = [spec for name, spec in fields.items() if name != "resolution"]
        if any(_dict(spec).get("required") for spec in others):
            continue
        resolution: str | None = None
        if "resolution" in fields:
            allowed = _list(_dict(fields["resolution"]).get("allowedValues"))
            names = [name for value in allowed if isinstance(name := _dict(value).get("name"), str)]
            if names:
                resolution = "Done" if "Done" in names else names[0]
            elif _dict(fields["resolution"]).get("required"):
                continue
        usable.append((str(entry.get("name") or ""), _Closing(str(number), resolution)))
    if preferred:
        named = [closing for name, closing in usable if name.casefold() == preferred.casefold()]
        if named:
            return named[0]
    return usable[0][1] if usable else None


def _allowed_labels(labels: Iterable[str]) -> list[str]:
    """`labels`, sorted and once each; one Jira would refuse raises before any call."""
    names = sorted(set(labels))
    for label in names:
        why = _LABELS.refuses(label)
        if why is not None:
            raise JiraError(400, f"label {label!r} {why}")
    return names


def _type_id(types: Mapping[str, str], name: str) -> str | None:
    wanted = name.casefold()
    return next((number for found, number in types.items() if found.casefold() == wanted), None)


def _jira_time(text: object) -> datetime | None:
    """A time as Jira writes it, `2026-01-01T10:00:00.000+0000`; None for anything else."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        return None


def _last_line(body: str) -> str:
    return next((line.strip() for line in reversed(body.splitlines()) if line.strip()), "")


def _key(key: str) -> str:
    if JIRA_KEYS.parse(key) != key:
        raise ValueError(f"{key!r} is not a Jira issue key such as ABC-12")
    return key


def _project(ref: str) -> str:
    """`ref` when it is a project key as stored; JQL quotes it, so nothing else may pass."""
    if normalize_project_key(ref) != ref:
        raise ValueError(f"{ref!r} is not a Jira project key such as ABC")
    return ref


def _dict(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _issue_state(raw: object, base_url: str) -> IssueState:
    issue = _dict(raw)
    fields = _dict(issue.get("fields"))
    category = _dict(_dict(fields.get("status")).get("statusCategory")).get("key")
    assignee = _dict(fields.get("assignee")).get("name")
    images = attachment_images(fields.get("attachment"), base_url)
    return IssueState(
        key=str(issue.get("key") or ""),
        title=str(fields.get("summary") or ""),
        body=wiki_to_markdown(fields.get("description"), image_url=images),
        state="closed" if category == "done" else "open",
        labels=frozenset(label for label in _list(fields.get("labels")) if isinstance(label, str)),
        assignees=(assignee,) if isinstance(assignee, str) and assignee else (),
    )


def _comment(raw: object, images: ImageUrl) -> CommentState:
    comment = _dict(raw)
    author = _dict(comment.get("author")).get("name")
    number = str(comment.get("id") or "")
    return CommentState(
        author=author if isinstance(author, str) else "",
        body=wiki_to_markdown(comment.get("body"), image_url=images),
        created_at=_OFFSET.sub(r"\1:\2", str(comment.get("created") or "")),
        id=int(number) if number.isdigit() else None,
    )


def _person(raw: object) -> TrackerPerson | None:
    entry = _dict(raw)
    user = entry.get("name")
    if not isinstance(user, str) or not user:
        return None
    name = entry.get("displayName")
    return TrackerPerson(user, name if isinstance(name, str) and name else user)


def _display_at(base_url: str) -> TrackerDisplay:
    return TrackerDisplay(
        kind="jira",
        name="Jira",
        ticket_noun="issue",
        ticket_url=f"{base_url}/browse/{{key}}",
        new_ticket_url=f"{base_url}/secure/CreateIssue!default.jspa",
    )


def _display(ref: str, settings: object) -> TrackerDisplay:
    del ref
    bag = settings.get("jira") if isinstance(settings, dict) else None
    try:
        base_url = check_jira_bag(bag)["base_url"]
    except ValueError:
        raise UnknownHost("the Jira address is not set") from None
    return _display_at(str(base_url))


def _failure(exc: BaseException) -> HostFailure | None:
    return HostFailure(exc.status, exc.reason) if isinstance(exc, JiraError) else None


_TRACKER: Final = TrackerEntry(
    kind="jira",
    name="Jira",
    keys=JIRA_KEYS,
    code_host=False,
    connection="jira",
    build=JiraTracker,
    failure=_failure,
    default_connection=jira_connection,
    display=_display,
    webhook=JiraWebhook(),
    labels=_LABELS,
    max_assignees=1,
    credentials=frozenset({JIRA_ACCESS_TOKEN, JIRA_WEBHOOK_SECRET}),
    webhook_credential=JIRA_WEBHOOK_SECRET,
    normalize_ref=normalize_project_key,
    settings=JIRA_SETTINGS,
    ref_label="Jira project key",
    ref_example="ABC",
)
register_tracker(_TRACKER)
