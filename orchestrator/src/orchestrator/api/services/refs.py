"""Turn the refs a caller types into rows. A project is named by its name, by the repo it reads
issues from (`db.models.intake_repo`), or by `id:N`. A ticket is named by its ref, its ticket
source's reference and its key (`spell_ref`; `owner/repo#N` on GitHub and GitLab), by its key with
a project, or by `id:N`. The project's tracker reads the key. `id:N` is factorial's own id, the
one a dashboard page names.

Every ref resolves within the caller's organization (design.md §2.11): an MCP token's, or an
assistant conversation's. A row in another organization is not found, never refused, so a caller
cannot learn that a name, a repo or an id exists elsewhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.keys import KeyGrammar
from orchestrator.adapters.registry import (
    UnknownHost,
    key_grammar,
    registered_trackers,
    tracker_kind_of,
)
from orchestrator.api.services.errors import Invalid, NotFound, Unavailable
from orchestrator.db.models import (
    Project,
    StepRun,
    Ticket,
    TicketSource,
    intake_column,
    intake_repo,
)
from orchestrator.events.read_models import latest_run

__all__ = [
    "IssueRef",
    "current_run",
    "resolve_issue",
    "resolve_project",
    "resolve_ticket",
    "spell_ref",
    "ticket_source",
]

_SPELLED = re.compile(r"(?P<reference>[^#\s]+)#(?P<key>[^#\s]+)")
# Explicit, so an all-digit issue number or project name is never read as a row id. Eighteen
# digits always fit the bigint key, so a longer id is a miss rather than a database error.
_ROW_ID = re.compile(r"^id:(?P<id>[0-9]{1,18})$")
_FORMS = "the ref an output gave (owner/repo#N on GitHub and GitLab), the key with project, or id:N"


def spell_ref(reference: str, key: str) -> str:
    """A ticket's ref: where its ticket source keeps it, then its key. Every output spells a ref
    this way, and `resolve_issue` reads it back."""
    return f"{reference}#{key}"


@dataclass(frozen=True)
class IssueRef:
    """An issue a caller named, admitted or not: the project that reads it and where it lives."""

    project: Project
    repo: str
    key: str


async def ticket_source(session: AsyncSession, project_id: int) -> TicketSource | None:
    """The project's one ticket source: `ticket_source.project_id` is unique."""
    return (
        await session.execute(select(TicketSource).where(TicketSource.project_id == project_id))
    ).scalar_one_or_none()


async def resolve_project(session: AsyncSession, organization_id: int, ref: str) -> Project:
    """A project of the organization, by its exact name, by `id:N`, or by the repo it reads issues
    from (case-insensitive).

    A repo that two projects read from is refused instead of guessed. Either guess would act on a
    project the caller did not mean.
    """
    named = (
        await session.execute(
            select(Project).where(Project.organization_id == organization_id, Project.name == ref)
        )
    ).scalar_one_or_none()
    if named is not None:
        return named
    by_id = _ROW_ID.match(ref)
    if by_id:
        found = (
            await session.execute(
                select(Project).where(
                    Project.organization_id == organization_id, Project.id == int(by_id["id"])
                )
            )
        ).scalar_one_or_none()
        if found is not None:
            return found
    elif "/" in ref:
        reading = await _reading_from(session, organization_id, ref)
        if reading is not None:
            return reading
    raise NotFound(
        f"No project has ID {by_id['id']}."
        if by_id
        else f"No project is named {ref} or reads issues from it.",
        # A bare number is most likely the id a dashboard page shows, but read as one it could
        # act on a project the caller did not mean, so it is refused with the id's form.
        tool_hint=f"Pass id:{ref} for the project with ID {ref}."
        if _ROW_ID.match(f"id:{ref}")
        else "Call factorial_projects_list to list them.",
        candidates=await _project_names(session, organization_id),
    )


async def _reading_from(session: AsyncSession, organization_id: int, ref: str) -> Project | None:
    """The one project whose ticket source is at `ref`, without regard to case. A reference two
    projects read from is refused instead of guessed: either guess would act on a project the
    caller did not mean."""
    matches = list(
        (
            await session.execute(
                select(Project)
                .outerjoin(TicketSource, TicketSource.project_id == Project.id)
                .where(
                    Project.organization_id == organization_id,
                    func.lower(intake_column()) == ref.lower(),
                )
                .order_by(Project.name)
            )
        )
        .scalars()
        .all()
    )
    if len(matches) > 1:
        raise Invalid(
            f"{ref} is the intake repository of {len(matches)} projects.",
            hint="Name the project instead.",
            candidates=[project.name for project in matches],
        )
    return matches[0] if matches else None


async def _project_names(session: AsyncSession, organization_id: int) -> list[str]:
    names = await session.scalars(
        select(Project.name)
        .where(Project.organization_id == organization_id)
        .order_by(Project.name)
        .limit(20)
    )
    return list(names.all())


async def _same_project(
    session: AsyncSession, organization_id: int, owner: Project, project: str | None, ref: str
) -> None:
    if (
        project is not None
        and (await resolve_project(session, organization_id, project)).id != owner.id
    ):
        raise Invalid(
            f"{ref} is in project {owner.name}, not {project}.",
            tool_hint="Drop the project argument or correct it.",
        )


async def _ticket_by_id(
    session: AsyncSession, organization_id: int, ticket_id: int, project: str | None
) -> Ticket:
    row = (
        await session.execute(
            select(Ticket)
            .join(Project, Project.id == Ticket.project_id)
            .where(Ticket.id == ticket_id, Project.organization_id == organization_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound(f"No ticket has ID {ticket_id}.")
    owner = (
        await session.execute(select(Project).where(Project.id == row.project_id))
    ).scalar_one()
    await _same_project(session, organization_id, owner, project, f"id:{ticket_id}")
    return row


async def resolve_issue(
    session: AsyncSession, organization_id: int, ticket: str, project: str | None
) -> IssueRef:
    """The issue a ref names, admitted or not. A ref (`spell_ref`) takes the project from its
    ticket source's reference, or with `project` checks that project's tickets are there: a
    reference several projects read from needs `project` to say which. A bare key needs
    `project`. Either way the project's tracker reads the key."""
    ref = ticket.strip()
    if by_id := _ROW_ID.match(ref):
        row = await _ticket_by_id(session, organization_id, int(by_id["id"]), project)
        owner = (
            await session.execute(select(Project).where(Project.id == row.project_id))
        ).scalar_one()
        return IssueRef(
            owner, intake_repo(owner, await ticket_source(session, owner.id)), row.external_key
        )
    if spelled := _SPELLED.fullmatch(ref):
        reference, key = spelled["reference"], spelled["key"]
        if not _a_key(key):
            raise _unreadable(ticket)
        if project is not None:
            owner = await resolve_project(session, organization_id, project)
        elif (reading := await _reading_from(session, organization_id, reference)) is not None:
            owner = reading
        else:
            raise NotFound(
                f"No project reads tickets from {reference}.",
                tool_hint="Call factorial_projects_list to list them.",
                candidates=await _project_names(session, organization_id),
            )
        source = await ticket_source(session, owner.id)
        where = intake_repo(owner, source)
        if where.lower() != reference.lower():
            raise Invalid(
                f"{ref} is not in project {owner.name}, which reads issues from {where}.",
                tool_hint="Drop the project argument or correct it.",
            )
        # A ref is exact: the key as the tracker spells it, never another spelling of it.
        if _keys(_tracker_kind(owner, source)).parse(key) != key:
            raise _unreadable(ticket)
        return IssueRef(owner, where, key)
    if not _a_key(ref):
        raise _unreadable(ticket)
    if project is None:
        raise Invalid(f"{ref} needs a project.", tool_hint=f"Pass project, or use {_FORMS}.")
    owner = await resolve_project(session, organization_id, project)
    source = await ticket_source(session, owner.id)
    key = _keys(_tracker_kind(owner, source)).parse(ref)
    if key is None:
        raise _unreadable(ticket)
    return IssueRef(owner, intake_repo(owner, source), key)


def _a_key(text: str) -> bool:
    """Whether an installed tracker reads `text` as a key. Anything else is refused before a
    project is looked up, so it is never reported as a project that does not exist."""
    return any(entry.keys.parse(text) is not None for entry in registered_trackers().values())


def _tracker_kind(owner: Project, source: TicketSource | None) -> str:
    return tracker_kind_of(owner, source.kind if source is not None else None)


def _keys(kind: str) -> KeyGrammar:
    try:
        return key_grammar(kind)
    except UnknownHost as exc:
        reason = str(exc)
        raise Unavailable(f"{reason[:1].upper()}{reason[1:]}.") from exc


def _unreadable(ticket: str) -> Invalid:
    return Invalid(f"Factorial can't read the ticket ref {ticket!r}.", tool_hint=f"Use {_FORMS}.")


async def resolve_ticket(
    session: AsyncSession, organization_id: int, ticket: str, project: str | None
) -> Ticket:
    """The admitted ticket a ref names. The project's single ticket source makes
    `(project_id, external_key)` unique, because `(ticket_source_id, external_key)` is."""
    ref = ticket.strip()
    if by_id := _ROW_ID.match(ref):
        return await _ticket_by_id(session, organization_id, int(by_id["id"]), project)
    issue = await resolve_issue(session, organization_id, ref, project)
    row = (
        await session.execute(
            select(Ticket).where(
                Ticket.project_id == issue.project.id,
                Ticket.external_key == issue.key,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound(
            f"{spell_ref(issue.repo, issue.key)} is not a ticket.",
            tool_hint="Call factorial_ticket_get to see why it is not admitted yet.",
        )
    return row


async def current_run(session: AsyncSession, ticket: Ticket) -> StepRun | None:
    """The run the ticket page shows: `latest_run`'s rule, the highest attempt at the step."""
    current = select(latest_run(StepRun.id)).where(Ticket.id == ticket.id).scalar_subquery()
    return await session.scalar(select(StepRun).where(StepRun.id == current))
