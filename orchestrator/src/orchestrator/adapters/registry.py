"""Tracker and forge registrations, and the factories built from them. Kind checks belong here,
not in the worker or API.

Each host's own module registers its `TrackerEntry` and `ForgeEntry` when it is imported. The
registry imports the shipped modules on its first lookup, so no lookup misses them.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.bindings import Bindings, ForgePort, ProjectBindings, TrackerPort
from orchestrator.adapters.connection import TrackerSettings
from orchestrator.adapters.display import HostDisplay, TrackerDisplay, UnknownHost
from orchestrator.adapters.keys import KeyGrammar
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.people import People, people_for
from orchestrator.adapters.split import forge_kind_of
from orchestrator.adapters.webhooks import TrackerWebhook
from orchestrator.config.scaffold.catalog import Forge
from orchestrator.db.models import Project, TicketSource, intake_repo

if TYPE_CHECKING:
    from orchestrator.github.host import GitHubBundle
    from orchestrator.gitlab.client import GitLabClient

__all__ = [
    "ConnectionResolver",
    "ForgeEntry",
    "ForgeFactory",
    "GitHubResolver",
    "GitLabResolver",
    "HostFailure",
    "TrackerEntry",
    "TrackerFactory",
    "UnknownHost",
    "credential_tracker",
    "display_for_settings",
    "display_of",
    "every_tracker_credential",
    "forge_kind_for",
    "forge_of",
    "host_failure",
    "host_registries",
    "is_code_host",
    "key_grammar",
    "people_of",
    "project_display",
    "project_forge",
    "project_people",
    "register_forge",
    "register_tracker",
    "registered_forges",
    "registered_trackers",
    "resolve_project_bindings",
    "resolve_project_tracker",
    "shown_tracker",
    "tracker_credentials",
    "tracker_display",
    "tracker_entry",
    "tracker_kind_for",
    "tracker_kind_of",
    "unbound_reason",
    "unregister",
]

TrackerFactory = Callable[[AsyncSession, Project], Awaitable[TrackerPort | None]]
ForgeFactory = Callable[[AsyncSession, Project], Awaitable[ForgePort | None]]
#: `(session, project) -> the project's GitHub bundle, or None` (`github.host.GitHubBundle`).
GitHubResolver = Callable[[AsyncSession, Project], Awaitable["GitHubBundle | None"]]
#: `(session, project) -> the project's own GitLab client, or None`.
GitLabResolver = Callable[[AsyncSession, Project], Awaitable["GitLabClient | None"]]
#: `(session, project) -> the project's connection to one host, or None when it has none`.
ConnectionResolver = Callable[[AsyncSession, Project], Awaitable[object | None]]


@dataclass(frozen=True, slots=True)
class HostFailure:
    """An HTTP error from a tracker or forge, whichever host raised it."""

    status: int | None
    #: The host's own words for it, for a message; two failures with one status are alike.
    reason: str | None = field(default=None, compare=False)


#: GitHub's limit, the strictest a shipped tracker has: a tracker that states none gets it.
_STRICTEST_LABELS: Final = LabelRule(max_chars=50)


def _stripped_ref(ref: str) -> str:
    stripped = ref.strip()
    if not stripped:
        raise ValueError("a ticket source needs a reference")
    return stripped


@dataclass(frozen=True, slots=True)
class TrackerEntry:
    """A ticket host Factorial can bind a project to.

    `connection` names the resolver `build` takes its argument from: `host_registries` resolves
    each name once per project, so a tracker and a forge that share one share the resolution.
    """

    kind: str
    name: str
    keys: KeyGrammar
    #: Whether this tracker's kind also hosts code, as a GitHub or GitLab ticket source does.
    code_host: bool
    connection: str
    build: Callable[[Any], TrackerPort]
    failure: Callable[[BaseException], HostFailure | None]
    #: The resolver for `connection` when the caller of `host_registries` gives none.
    default_connection: ConnectionResolver | None = None
    #: `(ref, project settings) -> how its tickets are named and linked`. Static, so a page
    #: shows links without decrypting a credential; the port's `ticket_href` is built the same
    #: way. None leaves the tracker without links (`tracker_display` refuses it).
    display: Callable[[str, object], TrackerDisplay] | None = None
    #: Its own deliveries' verifier and reader. None for a code host, whose deliveries arrive on
    #: its own routes.
    webhook: TrackerWebhook | None = None
    #: Which labels its tickets can carry.
    labels: LabelRule = _STRICTEST_LABELS
    #: How many assignees one ticket can hold; None for no limit.
    max_assignees: int | None = None
    #: The secret names its connection stores, through `PUT /projects/{id}/tracker-connection`.
    #: A code host's connection is set on Git source, so it declares none here.
    credentials: frozenset[str] = frozenset()
    #: Which of `credentials` verifies `webhook`'s deliveries; set exactly when `webhook` is. As
    #: one of them it is written only by the connection route and never reaches a run, which
    #: could otherwise sign a delivery itself.
    webhook_credential: str | None = None
    #: A ticket source's reference as this tracker stores it, or `ValueError` saying why it
    #: names nothing the tracker holds.
    normalize_ref: Callable[[str], str] = _stripped_ref
    #: Its non-secret connection settings, set beside `credentials`. None keeps none.
    settings: TrackerSettings | None = None
    #: What the ticket-source form calls the reference, and an example of one.
    ref_label: str = "Reference"
    ref_example: str = ""

    def __post_init__(self) -> None:
        if (self.webhook is None) != (self.webhook_credential is None):
            raise ValueError(
                f"the {self.kind} tracker names a webhook credential exactly when it has a webhook"
            )
        if self.webhook_credential is not None and self.webhook_credential not in self.credentials:
            raise ValueError(
                f"the {self.kind} tracker's webhook credential {self.webhook_credential} is not "
                "one of its credentials"
            )


@dataclass(frozen=True, slots=True)
class ForgeEntry:
    """A code host Factorial can bind a project to. `connection` is as `TrackerEntry`'s."""

    kind: str
    connection: str
    build: Callable[[Any], ForgePort]
    failure: Callable[[BaseException], HostFailure | None]
    #: At the host's default origin; `display_for` moves it to a project's own.
    display: HostDisplay
    default_connection: ConnectionResolver | None = None


_SHIPPED: Final = (
    "orchestrator.github.host",
    "orchestrator.gitlab.host",
    "orchestrator.jira.host",
)
_trackers: dict[str, TrackerEntry] = {}
_forges: dict[str, ForgeEntry] = {}


@cache
def _load_shipped() -> None:
    for module in _SHIPPED:
        importlib.import_module(module)


def register_tracker(entry: TrackerEntry) -> None:
    if entry.kind in _trackers:
        raise ValueError(f"a tracker named {entry.kind} is already registered")
    _trackers[entry.kind] = entry


def register_forge(entry: ForgeEntry) -> None:
    if entry.kind in _forges:
        raise ValueError(f"a code host named {entry.kind} is already registered")
    _forges[entry.kind] = entry


def unregister(kind: str) -> None:
    """Remove both entries of `kind`. For tests: nothing else takes a host away."""
    _trackers.pop(kind, None)
    _forges.pop(kind, None)


def registered_trackers() -> Mapping[str, TrackerEntry]:
    _load_shipped()
    return MappingProxyType(_trackers)


def registered_forges() -> Mapping[str, ForgeEntry]:
    _load_shipped()
    return MappingProxyType(_forges)


def tracker_entry(kind: str) -> TrackerEntry:
    entry = registered_trackers().get(kind)
    if entry is None:
        raise UnknownHost(f"no tracker named {kind} is installed")
    return entry


def key_grammar(kind: str) -> KeyGrammar:
    return tracker_entry(kind).keys


def tracker_credentials(kind: str) -> frozenset[str]:
    """The secret names `kind`'s connection stores; none for a kind that is not installed."""
    entry = registered_trackers().get(kind)
    return frozenset() if entry is None else entry.credentials


def every_tracker_credential() -> frozenset[str]:
    """Every registered tracker's credential names. None of them is ever a project secret,
    whichever tracker the project now has: a row left from an earlier kind is still a tracker's
    credential."""
    return frozenset().union(*(entry.credentials for entry in registered_trackers().values()))


def credential_tracker(name: str) -> TrackerEntry | None:
    """The registered tracker whose connection stores `name`, if any."""
    return next(
        (entry for entry in registered_trackers().values() if name in entry.credentials), None
    )


def tracker_display(kind: str, ref: str, settings: object) -> TrackerDisplay:
    """How the `kind` tracker names and links the tickets it keeps at `ref`."""
    display = tracker_entry(kind).display
    if display is None:
        raise UnknownHost(f"the tracker named {kind} has no links")
    return display(ref, settings)


def shown_tracker(kind: str | None, ref: str, settings: object) -> TrackerDisplay | None:
    """`tracker_display` for a project whose ticket source is of `kind`; before one exists, the
    Git source's host stands in, as in `tracker_kind_for`. None for a tracker that is not
    installed, which is never shown as another."""
    bag = settings if isinstance(settings, dict) else None
    try:
        return tracker_display(kind or forge_kind_of(None, bag) or "github", ref, settings)
    except UnknownHost:
        return None


def is_code_host(kind: str) -> bool:
    """Whether `kind` hosts code. A ticket source of such a kind is its own code host (decision
    64); any other kind, unknown ones included, is not."""
    return kind in registered_forges()


async def _source_kind(session: AsyncSession, project: Project) -> str | None:
    found = await session.execute(
        select(TicketSource.kind).where(TicketSource.project_id == project.id)
    )
    kind = found.scalar_one_or_none()
    return None if kind is None else str(kind)


def tracker_kind_of(project: Project, source_kind: str | None) -> str:
    """`source_kind`; before the project has a ticket source, the Git source's host stands in,
    so a project set up on GitLab is not read as GitHub in the meantime."""
    return str(source_kind) if source_kind is not None else forge_of(project, None)


async def tracker_kind_for(session: AsyncSession, project: Project) -> str:
    """`tracker_kind_of` for a caller holding only the project."""
    return tracker_kind_of(project, await _source_kind(session, project))


def people_of(project: Project, tracker_kind: str) -> People:
    """The project's people for a tracker of `tracker_kind`. A kind that is not installed hosts
    no code, so its tickets' people come from the map too."""
    entry = registered_trackers().get(tracker_kind)
    return people_for(project.settings, code_host_tracker=entry is not None and entry.code_host)


async def project_people(session: AsyncSession, project: Project) -> People:
    """`people_of` for a caller holding only the project."""
    return people_of(project, await tracker_kind_for(session, project))


def forge_kind_for(project: Project, tracker_kind: str | None) -> str | None:
    settings = project.settings if isinstance(project.settings, dict) else None
    return forge_kind_of(tracker_kind, settings)


def forge_of(project: Project, tracker_kind: str | None) -> Forge:
    """The host a project's template catalog and config files belong to (tech-stack decision
    88). Only GitLab is a second host; every other, including none, is GitHub."""
    return "gitlab" if forge_kind_for(project, tracker_kind) == "gitlab" else "github"


async def project_forge(session: AsyncSession, project: Project) -> Forge:
    """`forge_of` for a caller holding only the project."""
    return forge_of(project, await _source_kind(session, project))


def display_of(project: Project, tracker_kind: str | None) -> HostDisplay:
    return display_for_settings(tracker_kind, project.settings)


async def project_display(session: AsyncSession, project: Project) -> HostDisplay:
    """`display_of` for a caller holding only the project."""
    return display_of(project, await _source_kind(session, project))


async def unbound_reason(session: AsyncSession, project: Project) -> str:
    """Why `project` has no `ProjectBindings`, as a sentence: its tracker is not installed, or
    the connection its host needs is missing. An uninstalled tracker is never said to want a
    GitHub connection."""
    kind = await tracker_kind_for(session, project)
    try:
        tracker_entry(kind)
    except UnknownHost as exc:
        return f"{exc}."
    return display_of(project, kind).unconfigured


def display_for_settings(tracker_kind: str | None, settings: object) -> HostDisplay:
    """`display_of` for a caller holding the settings without the project row."""
    # Deferred: `forge.host` imports the display module this package re-exports.
    from orchestrator.forge.host import forge_host_for_settings

    return forge_host_for_settings(
        tracker_kind, settings if isinstance(settings, dict) else None
    ).display()


def host_failure(exc: BaseException) -> HostFailure | None:
    """The host's HTTP error behind `exc`, as the host that raised it reads it; None when `exc`
    is not one."""
    _load_shipped()
    for entry in (*_trackers.values(), *_forges.values()):
        failure = entry.failure(exc)
        if failure is not None:
            return failure
    return None


def host_registries(
    github: GitHubResolver,
    *,
    gitlab: GitLabResolver | None = None,
) -> tuple[dict[str, TrackerFactory], dict[str, ForgeFactory]]:
    """The tracker and forge factories for every registered host, by kind.

    `github`, and `gitlab` when given, are the caller's own resolvers for those connections, so a
    worker tick's memo, an API request's injected dependency and an MCP context's ports all
    hold; any other connection is its entry's `default_connection`, and a kind with neither has
    no factory. Each connection is resolved at most once per project per registry: a same-host
    project's tracker and forge share it rather than decrypting it twice.
    """
    given: dict[str, ConnectionResolver] = {"github": github}
    if gitlab is not None:
        given["gitlab"] = gitlab
    shared: dict[str, ConnectionResolver] = {}

    def resolver(name: str, default: ConnectionResolver | None) -> ConnectionResolver | None:
        if name not in shared:
            resolve = given.get(name, default)
            if resolve is None:
                return None
            shared[name] = _once_per_project(resolve)
        return shared[name]

    trackers: dict[str, TrackerFactory] = {}
    for kind, tracker in registered_trackers().items():
        resolve = resolver(tracker.connection, tracker.default_connection)
        if resolve is not None:
            trackers[kind] = _factory(resolve, tracker.build)
    forges: dict[str, ForgeFactory] = {}
    for kind, forge in registered_forges().items():
        resolve = resolver(forge.connection, forge.default_connection)
        if resolve is not None:
            forges[kind] = _factory(resolve, forge.build)
    return trackers, forges


def _factory[P](
    resolve: ConnectionResolver, build: Callable[[Any], P]
) -> Callable[[AsyncSession, Project], Awaitable[P | None]]:
    async def factory(session: AsyncSession, project: Project) -> P | None:
        connection = await resolve(session, project)
        return None if connection is None else build(connection)

    return factory


def _once_per_project[T](
    resolve: Callable[[AsyncSession, Project], Awaitable[T]],
) -> Callable[[AsyncSession, Project], Awaitable[T]]:
    found: dict[int, T] = {}

    async def once(session: AsyncSession, project: Project) -> T:
        if project.id not in found:
            found[project.id] = await resolve(session, project)
        return found[project.id]

    return once


async def _ticket_source(session: AsyncSession, project: Project) -> tuple[str, str]:
    """The kind of the project's tracker, and the reference its ticket source names."""
    source = (
        await session.execute(select(TicketSource).where(TicketSource.project_id == project.id))
    ).scalar_one_or_none()
    kind = tracker_kind_of(project, source.kind if source is not None else None)
    return kind, intake_repo(project, source)


async def resolve_project_tracker(
    session: AsyncSession, project: Project, *, trackers: Mapping[str, TrackerFactory]
) -> tuple[TrackerPort, str] | None:
    """The tracker side of `resolve_project_bindings` alone: the project's tracker and the
    ticket source's reference it is addressed by, or None when its kind has no factory or the
    port cannot be built. It builds no forge, so what acts on tickets alone is served while the
    project's code host connection is missing."""
    kind, ref = await _ticket_source(session, project)
    factory = trackers.get(kind)
    tracker = None if factory is None else await factory(session, project)
    return None if tracker is None else (tracker, ref)


async def resolve_project_bindings(
    session: AsyncSession,
    project: Project,
    *,
    trackers: Mapping[str, TrackerFactory],
    forges: Mapping[str, ForgeFactory],
) -> ProjectBindings | None:
    """One tracker, addressed by the ticket source's reference, and one forge, by the project's
    repository; None when a kind has no factory or either side cannot be built. Nothing falls
    back to another kind's host: a project whose own connection is missing is held, never read
    through someone else's."""
    tracker_kind, tracker_ref = await _ticket_source(session, project)
    host_kind = forge_kind_for(project, tracker_kind)
    tracker_factory = trackers.get(tracker_kind)
    forge_factory = forges.get(host_kind) if host_kind is not None else None
    if tracker_factory is None or forge_factory is None:
        return None
    tracker = await tracker_factory(session, project)
    if tracker is None:
        return None
    forge = await forge_factory(session, project)
    if forge is None:
        return None
    return ProjectBindings(
        Bindings(tracker, forge),
        code_repo=project.github_repo,
        tracker_ref=tracker_ref,
        people=people_of(project, tracker_kind),
    )
