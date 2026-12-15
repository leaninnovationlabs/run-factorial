"""GitHub as a tracker and as a forge. The worker never imports this; the registry does, and
importing it registers both."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Final, Protocol, runtime_checkable

from githubkit.exception import RequestFailed
from pydantic import SecretStr

from orchestrator.actions import ContractGitHub
from orchestrator.adapters.bindings import (
    ActivityItem,
    ActivityPage,
    CodeWrites,
    TicketWrites,
    TrackerCheck,
    TrackerPerson,
    activity_page,
)
from orchestrator.adapters.display import GITHUB_DISPLAY, HostDisplay, TrackerDisplay
from orchestrator.adapters.keys import NUMERIC_KEYS, KeyGrammar
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.registry import (
    ForgeEntry,
    HostFailure,
    TrackerEntry,
    register_forge,
    register_tracker,
)
from orchestrator.adapters.split import SourceForge, SourceTracker, login_matches
from orchestrator.adapters.state import CommentState, IssueState, StateSource
from orchestrator.forge.ca_file import CA_ENV_KEYS, write_run_ca_file
from orchestrator.forge.host import GITHUB_ORIGIN, ForgeHost, github_host
from orchestrator.forge.repos import github_source_ref
from orchestrator.github import GitHubProjector, issues
from orchestrator.github.client import GitHubClient
from orchestrator.github.errors import refusal_reason
from orchestrator.github.media import media_refs
from orchestrator.github.observer import create_repo_label, list_issues, repo_labels

__all__ = ["GitHubBundle", "GitHubForge", "GitHubTracker"]


@dataclass(frozen=True)
class _PastedCa:
    ca_pem: str
    ca_bundle: Path | None = None


class GitHubBundle(Protocol):
    """What the adapters read off a project's GitHub (`worker.context.ProjectGitHub`), declared
    here so this module does not import the worker."""

    @property
    def client(self) -> GitHubClient: ...
    @property
    def state_source(self) -> Callable[[str, str | None], StateSource]: ...
    @property
    def projector(self) -> Callable[[str], GitHubProjector]: ...
    @property
    def media(self) -> Any: ...
    @property
    def trees(self) -> Callable[[str, str], Awaitable[Sequence[Any]]]: ...
    @property
    def compare(self) -> Callable[[str, str, str], Awaitable[Any]]: ...
    @property
    def contract_github(self) -> Callable[[str], ContractGitHub] | None: ...
    @property
    def bot_login(self) -> str: ...


@runtime_checkable
class _IssueHome(Protocol):
    """A state source that says which repository its issue answer named
    (`GitHubStateSource.issue_home`): a transferred issue's old address answers with the new
    repository's issue."""

    @property
    def issue_home(self) -> str | None: ...


def _host(github: GitHubBundle) -> ForgeHost:
    """The host the connection was checked against; github.com without one."""
    connection = github.client.connection
    return connection.host if connection is not None else github_host(None)


def _tickets(origin: str, ref: str) -> TrackerDisplay:
    issues = f"{origin}/{ref}/issues"
    return TrackerDisplay(
        kind="github",
        name="GitHub",
        ticket_noun="issue",
        ticket_url=f"{issues}/{{key}}",
        new_ticket_url=f"{issues}/new",
    )


def _display(ref: str, settings: object) -> TrackerDisplay:
    return _tickets(github_host(settings).web_origin, ref)


#: How many pages of a ticket's timeline one read takes: a longer history shows its newest part.
_ACTIVITY_PAGES: Final = 10

_TIMELINE_EVENTS: Final = frozenset(
    {"labeled", "unlabeled", "assigned", "unassigned", "review_requested", "closed", "reopened",
     "renamed"}
)


_LAST_PAGE: Final = re.compile(r'[?&]page=(\d+)[^>]*>;\s*rel="last"')


def _last_page(link: str) -> int:
    """The page number a `Link` header's `rel="last"` names; 1 when there is no other page."""
    found = _LAST_PAGE.search(link)
    return int(found.group(1)) if found else 1


def github_activity(timeline: Sequence[Any], bot_login: str) -> list[ActivityItem]:
    """A GitHub issue timeline as activity: its comments, and the events the Ticket tab shows."""
    items: list[ActivityItem] = []
    for entry in timeline:
        if not isinstance(entry, dict):
            continue
        event = entry.get("event")
        at = entry.get("created_at")
        if not isinstance(at, str) or entry.get("id") is None:
            continue
        if event == "commented":
            user = entry.get("user") or {}
            items.append(
                ActivityItem(
                    kind="comment",
                    id=f"comment-{entry['id']}",
                    at=at,
                    actor=user.get("login"),
                    is_bot=_is_bot(user, bot_login),
                    body=entry.get("body") or "",
                )
            )
        elif event in _TIMELINE_EVENTS:
            actor = entry.get("actor") or {}
            label = (entry.get("label") or {}).get("name")
            items.append(
                ActivityItem(
                    kind="event",
                    id=f"event-{entry['id']}",
                    at=at,
                    actor=actor.get("login"),
                    is_bot=_is_bot(actor, bot_login),
                    event=event,
                    labels=(label,) if isinstance(label, str) else (),
                    detail=_event_detail(entry),
                )
            )
    return items


def _is_bot(user: Mapping[str, Any], bot_login: str) -> bool:
    login = user.get("login")
    return user.get("type") == "Bot" or (
        isinstance(login, str) and login_matches(login, bot_login)
    )


def _event_detail(entry: Mapping[str, Any]) -> str | None:
    match entry.get("event"):
        case "assigned" | "unassigned":
            return (entry.get("assignee") or {}).get("login")
        case "review_requested":
            reviewer = entry.get("requested_reviewer") or entry.get("requested_team") or {}
            return reviewer.get("login") or reviewer.get("name")
        case "renamed":
            return (entry.get("rename") or {}).get("to")
        case _:
            return None


@dataclass(frozen=True, slots=True)
class GitHubTracker:
    github: GitHubBundle
    kind: str = "github"

    @property
    def bot_login(self) -> str:
        return self.github.bot_login

    @property
    def closes_on_merge(self) -> bool:
        return True

    @property
    def keys(self) -> KeyGrammar:
        return NUMERIC_KEYS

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
        del ref
        return TrackerCheck("ok", "covered by the repository access row")

    def observe(self, ref: str, key: str) -> SourceTracker:
        return SourceTracker(self.github.state_source(ref, key), bot_login=self.bot_login)

    def writes(self, ref: str) -> TicketWrites:
        return self.github.projector(ref)

    async def ticket(self, ref: str, key: str) -> IssueState | None:
        source = self.github.state_source(ref, key)
        try:
            issue = await SourceTracker(source, bot_login=self.bot_login).issue()
        except RequestFailed as exc:
            if exc.response.status_code == 404:
                return None
            raise
        # A source that cannot say where the issue lives would pass a transferred one as `key`.
        if not isinstance(source, _IssueHome):
            raise TypeError(
                f"{type(source).__name__} does not say which repository its issue is in"
            )
        home = source.issue_home
        if home is None or home.casefold() != ref.casefold():
            return None
        return issue

    async def ticket_comments(self, ref: str, key: str) -> Sequence[CommentState]:
        return await self.observe(ref, key).issue_comments()

    def ticket_href(self, ref: str, key: str) -> str:
        return _tickets(_host(self.github).web_origin, ref).ticket_href(key)

    async def issue_activity(
        self, ref: str, key: str, *, before: str | None = None, limit: int = 100
    ) -> ActivityPage:
        api = await self.github.client.api(ref)
        url = f"/repos/{ref}/issues/{int(key)}/timeline"

        async def read(page: int) -> tuple[list[Any], str]:
            response = await api.arequest("GET", url, params={"per_page": 100, "page": page})
            batch = response.json()
            return (batch if isinstance(batch, list) else []), response.headers.get("link", "")

        # The timeline is oldest first: the newest entries are on the last pages.
        first, link = await read(1)
        last = _last_page(link)
        start = max(1, last - _ACTIVITY_PAGES + 1)
        raw: list[Any] = first if start == 1 else []
        for page in range(max(2, start), last + 1):
            batch, _ = await read(page)
            raw.extend(batch)
        return activity_page(github_activity(raw, self.bot_login), before=before, limit=limit)

    def media(self, ref: str) -> Any:
        del ref
        return self.github.media

    def media_refs(self, text: str) -> Sequence[Any]:
        return media_refs(text, self.github.client.web_origin)

    def is_delivery_author(self, login: str) -> bool:
        return bool(self.bot_login) and login.casefold() == self.bot_login.casefold()

    def inert_comment(self, body: str) -> str:
        return body

    async def candidates(self, ref: str) -> Sequence[IssueState]:
        return await list_issues(self.github.client, ref, state="open", listing="admission")

    async def listed_ticket(
        self, ref: str, key: str, labels: Sequence[str], listings: Any | None
    ) -> IssueState | None:
        if listings is None:
            return None
        return await listings.issue(self.github.client, ref, key, labels)

    def hold_until(self, ref: str) -> datetime | None:
        return self.github.client.backoff_until(ref)

    async def labels(self, ref: str) -> frozenset[str]:
        return await repo_labels(self.github.client, ref)

    async def create_label(self, ref: str, name: str, colour: str, description: str) -> None:
        await create_repo_label(self.github.client, ref, name, colour, description)

    async def assignable(self, ref: str, user: str) -> bool:
        return await issues.can_assign(self.github.client, ref, user)

    async def find_people(self, ref: str, query: str) -> Sequence[TrackerPerson]:
        del ref, query
        return ()

    async def name_people(self, ref: str, ids: Sequence[str]) -> Mapping[str, str]:
        del ref, ids
        return {}

    async def create_ticket(
        self,
        ref: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str],
        assignees: Sequence[str],
    ) -> IssueState:
        return await issues.open_issue(
            self.github.client, ref, title=title, body=body, labels=labels, assignees=assignees
        )

    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        return await issues.find_marked(
            self.github.client, ref, marker, creator=creator, since=since
        )


@dataclass(frozen=True, slots=True)
class GitHubForge:
    github: GitHubBundle
    kind: str = "github"
    withheld_secrets: frozenset[str] = frozenset()
    #: Left None, the connection's checked host.
    display: HostDisplay = None  # pyright: ignore[reportAssignmentType]

    def __post_init__(self) -> None:
        if self.display is None:
            object.__setattr__(self, "display", _host(self.github).display())

    @property
    def bot_login(self) -> str:
        return self.github.bot_login

    def observe(self, repo: str) -> SourceForge:
        return SourceForge(self.github.state_source(repo, None), bot_login=self.bot_login)

    def writes(self, repo: str) -> CodeWrites:
        return self.github.projector(repo)

    def contract(self, repo: str) -> ContractGitHub:
        if self.github.contract_github is None:
            raise RuntimeError("no GitHub action surface is configured")
        return self.github.contract_github(repo)

    def media(self, repo: str) -> Any:
        del repo
        return self.github.media

    def media_refs(self, text: str) -> Sequence[Any]:
        return media_refs(text, self.github.client.web_origin)

    def is_delivery_author(self, login: str) -> bool:
        return bool(self.bot_login) and login.casefold() == self.bot_login.casefold()

    def hold_until(self, repo: str) -> datetime | None:
        return self.github.client.backoff_until(repo)

    async def trees(self, repo: str, sha: str) -> Sequence[Any]:
        return await self.github.trees(repo, sha)

    async def compare(self, repo: str, base: str, head: str) -> Any:
        return await self.github.compare(repo, base, head)

    async def grant_run_secrets(
        self,
        repo: str,
        run_id: int,
        *,
        now: datetime,
        permissions: Mapping[str, str],
    ) -> Mapping[str, SecretStr]:
        del now
        client = self.github.client
        minted = await client.mint_run_token(repo, permissions)
        # A stored connection token is the project's, never the run's to revoke.
        if minted.expires_at is not None:
            # A run is minted again only to resume a stopped session (`_resume_session`), so the
            # replaced token is already out of use.
            await client.hold_run_token(repo, run_id, minted.token)
        granted: dict[str, SecretStr] = {"GH_TOKEN": minted.token}
        if self.bot_login:
            granted["FACTORIAL_BOT_LOGIN"] = SecretStr(self.bot_login)
        host = _host(self.github)
        if host.web_origin != GITHUB_ORIGIN:
            granted["GIT_FORGE"] = SecretStr("github")
            granted["GIT_HTTP_HOST"] = SecretStr(host.git_host)
            granted["GIT_API_URL"] = SecretStr(host.api_url)
        if host.ca_pem:
            ca_name = f"factorial-github-ca-{repo.replace('/', '-')}.pem"
            ca_path = write_run_ca_file(_PastedCa(host.ca_pem), Path(gettempdir()) / ca_name)
            if ca_path is not None:
                for env_key in CA_ENV_KEYS:
                    granted[env_key] = SecretStr(str(ca_path))
        return granted

    async def release_run_credential(self, repo: str, run_id: int) -> None:
        del repo
        await self.github.client.release_run_token(run_id)

    async def sweep_run_credentials(self, repo: str, *, active_run_ids: frozenset[int]) -> int:
        return await self.github.client.release_run_tokens_except(repo, active_run_ids)


def _failure(exc: BaseException) -> HostFailure | None:
    if not isinstance(exc, RequestFailed):
        return None
    return HostFailure(exc.response.status_code, refusal_reason(exc))


_TRACKER: Final = TrackerEntry(
    kind="github",
    name="GitHub",
    keys=NUMERIC_KEYS,
    code_host=True,
    connection="github",
    build=GitHubTracker,
    failure=_failure,
    display=_display,
    labels=LabelRule(max_chars=50),
    normalize_ref=github_source_ref,
    ref_label="Issues repository",
    ref_example="acme/app",
)
register_tracker(_TRACKER)
register_forge(
    ForgeEntry(
        kind="github",
        connection="github",
        build=lambda github: GitHubForge(github),
        failure=_failure,
        display=GITHUB_DISPLAY,
    )
)
