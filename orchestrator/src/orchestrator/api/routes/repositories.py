"""The repository list behind a Git source's picker (`api.services.repository_search`).

A person's own dashboard session alone: the body may name any host, so each person has a limit,
and the searches running at once are bounded.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Request, status

from orchestrator.access import Permission
from orchestrator.api.access import needs
from orchestrator.api.deps import OrganizationDep, SessionDep
from orchestrator.api.guards import NoEchoRoute
from orchestrator.api.ratelimit import RateLimit
from orchestrator.api.routes.github_app import DashboardPersonDep
from orchestrator.api.schemas.admin import RepositorySearchIn, RepositorySearchOut
from orchestrator.api.services.errors import Forbidden
from orchestrator.api.services.repository_search import (
    HttpFactory,
    open_http,
    search_repositories,
)

__all__ = ["RepositorySearches", "org_router", "repository_http_dependency"]

#: The body carries a credential: a 422 never echoes the input.
org_router = APIRouter(tags=["repositories"], route_class=NoEchoRoute)

PER_MINUTE: Final = 10
AT_ONCE: Final = 8
PER_ORGANIZATION: Final = 2


class RepositorySearches:
    """One app's count (`app.state.repository_searches`)."""

    def __init__(self) -> None:
        self._limit = RateLimit(PER_MINUTE, 60.0)
        #: person -> organization
        self._running: dict[int, int] = {}

    @asynccontextmanager
    async def one(self, user_id: int, organization_id: int) -> AsyncIterator[None]:
        wait = self._limit.retry_after(str(user_id))
        if wait is not None:
            raise _later("Too many repository lists. Try again in a minute.", wait)
        if user_id in self._running:
            raise _later("A repository list is loading already. Wait for it to finish.", 5)
        ours = sum(1 for other in self._running.values() if other == organization_id)
        if len(self._running) >= AT_ONCE or ours >= PER_ORGANIZATION:
            raise _later("Too many repository lists are loading. Try again in a moment.", 5)
        self._running[user_id] = organization_id
        try:
            yield
        finally:
            del self._running[user_id]


def _later(detail: str, seconds: float) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        detail,
        headers={"Retry-After": str(max(1, math.ceil(seconds)))},
    )


def repository_http_dependency() -> HttpFactory:
    return open_http


@org_router.post("/repositories/search", response_model=RepositorySearchOut)
@needs(Permission.PROJECTS_MANAGE)
async def search(
    payload: RepositorySearchIn,
    request: Request,
    session: SessionDep,
    organization: OrganizationDep,
    person: DashboardPersonDep,
    http_for: Annotated[HttpFactory, Depends(repository_http_dependency)],
) -> RepositorySearchOut:
    """What the credential reaches, to pick from. It grants nothing: the save checks the
    repository with the credential it stores."""
    if person is None:
        raise Forbidden("Sign in to the dashboard to list repositories.")
    searches: RepositorySearches = request.app.state.repository_searches
    async with searches.one(person.user_id, organization.id):
        return await search_repositories(session, organization.id, payload, http_for=http_for)
