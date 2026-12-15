"""GitLab as a tracker and as a forge. The worker never imports this; the registry does, and
importing it registers both."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Final

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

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
from orchestrator.adapters.display import GITLAB_DISPLAY, HostDisplay, TrackerDisplay, display_for
from orchestrator.adapters.keys import NUMERIC_KEYS, KeyGrammar, issue_number
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.registry import (
    ForgeEntry,
    HostFailure,
    TrackerEntry,
    register_forge,
    register_tracker,
)
from orchestrator.adapters.split import SourceForge, SourceTracker, login_matches
from orchestrator.adapters.state import CommentState, IssueState
from orchestrator.db.models import Project
from orchestrator.forge.ca_file import CA_ENV_KEYS, write_run_ca_file
from orchestrator.forge.host import forge_host_for_settings
from orchestrator.forge.repos import gitlab_source_ref
from orchestrator.gitlab import (
    GitLabContractOps,
    GitLabMedia,
    GitLabProjector,
    GitLabStateSource,
    issues,
)
from orchestrator.gitlab.client import GitLabClient, GitLabError, quote_project
from orchestrator.gitlab.contents import GitLabContents
from orchestrator.gitlab.media import gitlab_media_refs
from orchestrator.gitlab.observer import gitlab_views, list_issues
from orchestrator.gitlab.readiness import create_repo_label, repo_labels
from orchestrator.gitlab.run_token import (
    mint_project_run_token,
    revoke_project_run_tokens,
    sweep_project_run_tokens,
)
from runtime.gitlab_delivery import gitlab_delivery_author

__all__ = ["GitLabForge", "GitLabTracker", "gitlab_client"]


def _tickets(origin: str, ref: str) -> TrackerDisplay:
    issues = f"{origin.rstrip('/')}/{ref}/-/issues"
    return TrackerDisplay(
        kind="gitlab",
        name="GitLab",
        ticket_noun="issue",
        ticket_url=f"{issues}/{{key}}",
        new_ticket_url=f"{issues}/new",
    )


def _display(ref: str, settings: object) -> TrackerDisplay:
    return _tickets(forge_host_for_settings("gitlab", settings).web_origin, ref)


#: The slash of every line whose first character other than white space is `/`. GitLab runs
#: such a line of a note as a quick action. Lines inside a code fence are matched too: whether
#: GitLab skips a fence depends on its version's parser (one reads ``` fences alone, one reads
#: the Markdown), and a line this kept that GitLab reads would run.
_QUICK_ACTION_SLASH: Final = re.compile(r"^([^\S\n]*)/", re.MULTILINE)
#: Zero width and not white space, so a line that begins with it is no quick action, and the
#: note reads as written.
_ZERO_WIDTH_SPACE: Final = "\u200b"


def gitlab_activity(
    notes: Sequence[Any],
    label_events: Sequence[Any],
    state_events: Sequence[Any],
    bot_login: str,
) -> list[ActivityItem]:
    """A GitLab issue's notes and resource events as activity. A system note repeats what the
    resource events say, in GitLab's words, so it is dropped."""
    items: list[ActivityItem] = []
    for note in notes:
        if not isinstance(note, dict) or note.get("system"):
            continue
        if isinstance(note.get("created_at"), str):
            author = note.get("author") or {}
            items.append(
                ActivityItem(
                    kind="comment",
                    id=f"note-{note['id']}",
                    at=note["created_at"],
                    actor=author.get("username"),
                    is_bot=_is_bot(author, bot_login),
                    body=note.get("body") or "",
                )
            )
    for event in label_events:
        if not isinstance(event, dict) or event.get("action") not in ("add", "remove"):
            continue
        if not isinstance(event.get("created_at"), str):
            continue
        user = event.get("user") or {}
        label = (event.get("label") or {}).get("name")
        items.append(
            ActivityItem(
                kind="event",
                id=f"label-{event['id']}",
                at=event["created_at"],
                actor=user.get("username"),
                is_bot=_is_bot(user, bot_login),
                event="labeled" if event["action"] == "add" else "unlabeled",
                labels=(label,) if isinstance(label, str) else (),
            )
        )
    for event in state_events:
        if not isinstance(event, dict) or event.get("state") not in ("closed", "reopened"):
            continue
        if not isinstance(event.get("created_at"), str):
            continue
        user = event.get("user") or {}
        items.append(
            ActivityItem(
                kind="event",
                id=f"state-{event['id']}",
                at=event["created_at"],
                actor=user.get("username"),
                is_bot=_is_bot(user, bot_login),
                event=event["state"],
            )
        )
    return items


def _is_bot(user: Mapping[str, Any], bot_login: str) -> bool:
    login = user.get("username")
    return bool(user.get("bot")) or (isinstance(login, str) and login_matches(login, bot_login))


@dataclass(frozen=True, slots=True)
class GitLabTracker:
    client: GitLabClient
    kind: str = "gitlab"

    @property
    def bot_login(self) -> str:
        return self.client.settings.bot_login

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
        number = issue_number(key)
        if number is None:
            raise ValueError(f"{key!r} is not a GitLab issue number")
        tracker, _ = gitlab_views(
            GitLabStateSource(self.client, ref, number), bot_login=self.bot_login
        )
        return tracker

    def writes(self, ref: str) -> TicketWrites:
        return GitLabProjector(self.client, ref)

    async def ticket(self, ref: str, key: str) -> IssueState | None:
        try:
            return await self.observe(ref, key).issue()
        except GitLabError as exc:
            if exc.status_code == 404:
                return None
            raise

    async def ticket_comments(self, ref: str, key: str) -> Sequence[CommentState]:
        return await self.observe(ref, key).issue_comments()

    def ticket_href(self, ref: str, key: str) -> str:
        origin = self.client.settings.base_url or GITLAB_DISPLAY.origin
        return _tickets(origin, ref).ticket_href(key)

    async def issue_activity(
        self, ref: str, key: str, *, before: str | None = None, limit: int = 100
    ) -> ActivityPage:
        number = issue_number(key)
        if number is None:
            raise ValueError(f"{key!r} is not a GitLab issue number")
        base = f"/projects/{quote_project(ref)}/issues/{number}"
        # Desc: past the page cap, the oldest notes are the ones dropped.
        notes = await self.client.paginate(f"{base}/notes", sort="desc")
        labels = await self.client.paginate(f"{base}/resource_label_events")
        states = await self.client.paginate(f"{base}/resource_state_events")
        items = gitlab_activity(notes, labels, states, self.bot_login)
        return activity_page(items, before=before, limit=limit)

    def media(self, ref: str) -> Any:
        del ref
        return lambda _repo, _c=self.client: GitLabMedia(_c, _repo)

    def media_refs(self, text: str) -> Sequence[Any]:
        return gitlab_media_refs(text)

    def is_delivery_author(self, login: str) -> bool:
        return gitlab_delivery_author(login, self.bot_login)

    def inert_comment(self, body: str) -> str:
        """`body` with a zero-width space before the slash of each line GitLab would run."""
        return _QUICK_ACTION_SLASH.sub(rf"\1{_ZERO_WIDTH_SPACE}/", body)

    async def candidates(self, ref: str) -> Sequence[IssueState]:
        return await list_issues(self.client, ref, state="opened")

    async def listed_ticket(
        self, ref: str, key: str, labels: Sequence[str], listings: Any | None
    ) -> IssueState | None:
        del ref, key, labels, listings
        return None

    def hold_until(self, ref: str) -> datetime | None:
        del ref
        return None

    async def labels(self, ref: str) -> frozenset[str]:
        return await repo_labels(self.client, ref)

    async def create_label(self, ref: str, name: str, colour: str, description: str) -> None:
        await create_repo_label(self.client, ref, name, colour, description)

    async def assignable(self, ref: str, user: str) -> bool:
        return await issues.can_assign(self.client, ref, user)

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
            self.client, ref, title=title, body=body, labels=labels, assignees=assignees
        )

    async def find_marked(
        self, ref: str, marker: str, *, creator: str, since: datetime
    ) -> IssueState | None:
        return await issues.find_marked(self.client, ref, marker, creator=creator, since=since)


@dataclass(frozen=True, slots=True)
class GitLabForge:
    client: GitLabClient
    kind: str = "gitlab"
    withheld_secrets: frozenset[str] = frozenset({"GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET"})

    @property
    def bot_login(self) -> str:
        return self.client.settings.bot_login

    @property
    def display(self) -> HostDisplay:
        return display_for("gitlab", origin=self.client.settings.base_url or None)

    def observe(self, repo: str) -> SourceForge:
        source = GitLabStateSource(self.client, repo, None)
        _, forge = gitlab_views(source, bot_login=self.bot_login)
        return forge

    def writes(self, repo: str) -> CodeWrites:
        return GitLabProjector(self.client, repo)

    def contract(self, repo: str) -> ContractGitHub:
        return GitLabContractOps(self.client, repo)

    def media(self, repo: str) -> Any:
        return lambda _repo, _c=self.client: GitLabMedia(_c, _repo)

    def media_refs(self, text: str) -> Sequence[Any]:
        return gitlab_media_refs(text)

    def is_delivery_author(self, login: str) -> bool:
        return gitlab_delivery_author(login, self.bot_login)

    def hold_until(self, repo: str) -> datetime | None:
        del repo
        return None

    async def trees(self, repo: str, sha: str) -> Sequence[Any]:
        return await GitLabContents(self.client).tree(repo, sha)

    async def compare(self, repo: str, base: str, head: str) -> Any:
        return await GitLabContents(self.client).compare(repo, base, head)

    async def grant_run_secrets(
        self,
        repo: str,
        run_id: int,
        *,
        now: datetime,
        permissions: Mapping[str, str],
    ) -> Mapping[str, SecretStr]:
        del permissions
        minted = SecretStr(await mint_project_run_token(self.client, repo, run_id, now=now))
        granted: dict[str, SecretStr] = {
            "GH_TOKEN": minted,
            "GITLAB_TOKEN": minted,
            "GIT_FORGE": SecretStr("gitlab"),
        }
        host = self.client.settings.host
        if host:
            granted["GIT_HTTP_HOST"] = SecretStr(host)
        if self.bot_login:
            granted["FACTORIAL_BOT_LOGIN"] = SecretStr(self.bot_login)
        ca_name = f"factorial-gitlab-ca-{repo.replace('/', '-')}.pem"
        ca_path = write_run_ca_file(self.client.settings, Path(gettempdir()) / ca_name)
        if ca_path is not None:
            located = SecretStr(str(ca_path))
            for env_key in CA_ENV_KEYS:
                granted[env_key] = located
        return granted

    async def release_run_credential(self, repo: str, run_id: int) -> None:
        await revoke_project_run_tokens(self.client, repo, run_id)

    async def sweep_run_credentials(self, repo: str, *, active_run_ids: frozenset[int]) -> int:
        return await sweep_project_run_tokens(self.client, repo, active_run_ids=active_run_ids)


async def gitlab_client(session: AsyncSession, project: Project) -> GitLabClient | None:
    """The project's own GitLab client; None without its credentials or on a refused host."""
    # Looked up per call, not at import, so a stand-in for `client_for_project` always applies.
    from orchestrator.gitlab import project_client

    return await project_client.client_for_project(session, project)


def _failure(exc: BaseException) -> HostFailure | None:
    return HostFailure(exc.status_code, str(exc)) if isinstance(exc, GitLabError) else None


_TRACKER: Final = TrackerEntry(
    kind="gitlab",
    name="GitLab",
    keys=NUMERIC_KEYS,
    code_host=True,
    connection="gitlab",
    build=GitLabTracker,
    failure=_failure,
    default_connection=gitlab_client,
    display=_display,
    labels=LabelRule(max_chars=255),
    normalize_ref=gitlab_source_ref,
    ref_label="GitLab project",
    ref_example="acme/app",
)
register_tracker(_TRACKER)
register_forge(
    ForgeEntry(
        kind="gitlab",
        connection="gitlab",
        build=GitLabForge,
        failure=_failure,
        display=GITLAB_DISPLAY,
        default_connection=gitlab_client,
    )
)
