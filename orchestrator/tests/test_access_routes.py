"""Every guarded route names its permission, and the guard can find its organization
(design.md §7.19). The guard refuses a route that names nothing, so this test is what turns a
forgotten `@needs` into a red build rather than a route nobody can reach. Every router outside
the guard is named here, so a new one is a decision someone made."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

from orchestrator.access import Permission
from orchestrator.access.decision import OWNER_PARAMS
from orchestrator.api.access import GUARD, declared_need
from orchestrator.api.main import create_app
from orchestrator.api.routes import accounts, github_app, health, pages, webhooks
from orchestrator.api.routes import auth as auth_routes
from orchestrator.plans import load_plans

#: Every router outside GUARD. Each takes no credential or checks its own.
UNGUARDED = (
    health.router,
    webhooks.router,
    *load_plans().webhook_routers(),
    auth_routes.router,
    accounts.router,
    github_app.router,
    pages.router,
)


def _routers(app: FastAPI) -> Iterator[tuple[Any, APIRouter]]:
    """Each `(include context, router)` the app includes."""
    for included in app.router.routes:
        context = getattr(included, "include_context", None)
        router = getattr(included, "original_router", None)
        if context is not None and router is not None:
            yield context, router


def _guarded() -> Iterator[tuple[str, APIRoute]]:
    for context, router in _routers(create_app()):
        if not any(dep is GUARD for dep in context.dependencies):
            continue
        for route in router.routes:
            if isinstance(route, APIRoute):
                yield context.prefix + route.path, route


def test_the_guard_covers_the_api() -> None:
    assert sum(1 for _ in _guarded()) > 100


def test_every_guarded_route_names_what_it_needs() -> None:
    bare = [path for path, route in _guarded() if declared_need(route.endpoint) is None]
    assert bare == []


def test_a_route_that_needs_a_permission_names_its_organization() -> None:
    """`organization_of` reads the first owner parameter the path holds; a permission on a path
    with none could never be granted to a member."""
    lost = [
        path
        for path, route in _guarded()
        if isinstance(declared_need(route.endpoint), Permission)
        and not set(re.findall(r"\{(\w+)", path)) & set(OWNER_PARAMS)
    ]
    assert lost == []


def test_every_unguarded_router_is_named_here() -> None:
    unguarded = [
        router
        for context, router in _routers(create_app())
        if not any(dep is GUARD for dep in context.dependencies)
    ]
    assert len(unguarded) == len(UNGUARDED)
    assert {id(router) for router in unguarded} == {id(router) for router in UNGUARDED}


def test_the_app_holds_nothing_outside_a_router() -> None:
    loose = [
        item
        for item in create_app().router.routes
        if getattr(item, "original_router", None) is None
    ]
    assert loose == []
