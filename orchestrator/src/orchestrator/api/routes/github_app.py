"""Signing in to the deployment's GitHub App, to prove which repositories a person administers.

The browser carries one cookie from `start` to the callback: the state, the PKCE verifier and
where to return, with the person, the organization and the dashboard session they belong to, under
this deployment's signature. The callback takes it only in the browser, the session and the
account that started, so a callback someone else completes, or a cookie someone else planted,
proves nothing. The session and the role are read again after GitHub has answered.

These are navigations, so they read the session cookie alone: the API token signs in no one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.access import Permission
from orchestrator.access.decision import Caller, Forbidden, NotMember, authorize
from orchestrator.api.access import CallerDep, needs
from orchestrator.api.deps import (
    NO_STORE,
    AccountSessionsDep,
    OrganizationDep,
    SessionDep,
    SettingsDep,
)
from orchestrator.api.routes.auth import (
    app_root,
    cookies_secure,
    local_path,
    pkce_challenge,
    pkce_verifier,
)
from orchestrator.api.schemas.admin import GitHubAppOut, ProvenRepositoryOut
from orchestrator.api.services import github_app as service
from orchestrator.api.services.errors import Forbidden as ServiceForbidden
from orchestrator.api.services.github_app import Person
from orchestrator.api.sessions import SESSION_COOKIE, derive_key, verified_session
from orchestrator.db.models import Organization
from orchestrator.factorial.runtimes import SLUG_RE
from orchestrator.settings import APP_PREFIX, Settings

__all__ = ["DashboardPersonDep", "github_app_http_dependency", "org_router", "router"]

log = logging.getLogger(__name__)

router = APIRouter(tags=["github-app"])
org_router = APIRouter(tags=["github-app"])

FLOW_COOKIE: Final = "sf_github_app"
FLOW_SECONDS: Final = 600
_FLOW_KEY: Final = b"github-app-flow-v1"
_PATH: Final = "/auth/github-app"
#: What the dashboard reads the outcome from.
_OUTCOME: Final = "github_app"


async def github_app_http_dependency() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        yield client


GitHubAppHttpDep = Annotated[httpx.AsyncClient, Depends(github_app_http_dependency)]


@dataclass(frozen=True, slots=True)
class _Flow:
    state: str
    verifier: str
    user_id: int
    organization_id: int
    session_key: str
    next: str
    expires: int


def _sign(payload: str, settings: Settings) -> str:
    key = derive_key(settings.api_token.get_secret_value(), _FLOW_KEY)
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def _packed(flow: _Flow, settings: Settings) -> str:
    raw = json.dumps(asdict(flow), separators=(",", ":")).encode()
    payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"{payload}.{_sign(payload, settings)}"


def _unpacked(cookie: str | None, settings: Settings) -> _Flow | None:
    """The flow this deployment signed, unexpired, or None, as for one of another release's shape.
    An unset API token signs nothing."""
    if not cookie or not cookie.isascii() or not settings.api_token.get_secret_value():
        return None
    payload, _, signature = cookie.partition(".")
    if not hmac.compare_digest(signature, _sign(payload, settings)):
        return None
    try:
        flow = _Flow(**json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))))
    except (TypeError, ValueError):
        return None
    return flow if flow.expires > datetime.now(UTC).timestamp() else None


async def _person(request: Request, session: AsyncSession, settings: Settings) -> Person | None:
    cookie = request.cookies.get(SESSION_COOKIE)
    signed = verified_session(
        cookie, api_token=settings.api_token.get_secret_value(), now=datetime.now(UTC)
    )
    if signed is None or cookie is None:
        return None
    return await service.person_of(session, signed, cookie, settings)


async def _dashboard_person(
    request: Request, session: SessionDep, settings: SettingsDep, caller: CallerDep
) -> Person | None:
    """The signed-in person behind a guarded request. None for the API token, even beside a
    session cookie: the guard admitted the operator then, and checked no role."""
    return None if caller.operator else await _person(request, session, settings)


DashboardPersonDep = Annotated[Person | None, Depends(_dashboard_person)]


def _redirect_uri(settings: Settings) -> str:
    # Configuration, never the request: GitHub sends the code wherever this says.
    return f"{settings.auth.external_url.strip().rstrip('/')}{APP_PREFIX}{_PATH}/callback"


def _require_available(settings: Settings) -> None:
    if not service.available(settings):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "The Factorial GitHub App is not set up here."
        )


def _back(root: str, target: str, outcome: str, *, ended: bool = True) -> RedirectResponse:
    """To `target`, a path on this origin, with the outcome as one closed word. `ended` is
    whether the request was the flow's own, which then is over."""
    parts = urlsplit(target)
    query = [pair for pair in parse_qsl(parts.query, keep_blank_values=True) if pair[0] != _OUTCOME]
    url = urlunsplit(("", "", parts.path, urlencode([*query, (_OUTCOME, outcome)]), parts.fragment))
    response = RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    if ended:
        response.delete_cookie(FLOW_COOKIE, path=f"{root}{_PATH}")
    response.headers.update(NO_STORE)
    return response


def _authorize_url(flow: _Flow, settings: Settings) -> str:
    params = {
        "client_id": settings.github_app.client_id,
        "redirect_uri": _redirect_uri(settings),
        "state": flow.state,
        "code_challenge": pkce_challenge(flow.verifier),
        "code_challenge_method": "S256",
        # Without it GitHub answers at once as whichever account this browser is signed in to.
        "prompt": "select_account",
    }
    return f"{service.AUTHORIZE_URL}?{urlencode(params)}"


def _install_url(flow: _Flow, settings: Settings) -> str:
    query = urlencode({"state": flow.state})
    return f"https://github.com/apps/{settings.github_app.slug}/installations/new?{query}"


def _flow_for(request: Request, settings: Settings, state: str | None) -> _Flow | None:
    """The flow this browser started, when `state` is its own."""
    flow = _unpacked(request.cookies.get(FLOW_COOKIE), settings)
    if flow is None or not state or not hmac.compare_digest(state.encode(), flow.state.encode()):
        return None
    return flow


@router.get(f"{_PATH}/start")
async def start(
    request: Request,
    settings: SettingsDep,
    account_sessions: AccountSessionsDep,
    org: Annotated[str, Query(pattern=SLUG_RE.pattern)],
    next_path: Annotated[str | None, Query(alias="next")] = None,
    install: bool = False,
) -> RedirectResponse:
    """With `install`, GitHub's install page comes first, and its return to `setup` goes on to
    the sign-in under the same flow: one trip for a first connection."""
    _require_available(settings)
    root = app_root(request)
    # A navigation: a refusal goes back to the page, never to a JSON error.
    target = local_path(next_path, root) or f"{root}/"
    async with account_sessions() as session:
        person = await _person(request, session, settings)
        if person is None:
            return _back(root, target, "retry", ended=False)
        organization_id = await session.scalar(
            select(Organization.id).where(Organization.slug == org)
        )
        try:
            if organization_id is None:
                raise NotMember
            await authorize(
                session, Caller(person.email), organization_id, Permission.PROJECTS_MANAGE
            )
        except (NotMember, Forbidden):
            return _back(root, target, "refused", ended=False)
    flow = _Flow(
        state=secrets.token_urlsafe(32),
        verifier=pkce_verifier(),
        user_id=person.user_id,
        organization_id=organization_id,
        session_key=person.session_key,
        next=target,
        expires=int(datetime.now(UTC).timestamp()) + FLOW_SECONDS,
    )
    first = _install_url(flow, settings) if install else _authorize_url(flow, settings)
    response = RedirectResponse(first, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        FLOW_COOKIE,
        _packed(flow, settings),
        max_age=FLOW_SECONDS,
        httponly=True,
        secure=cookies_secure(settings),
        samesite="lax",
        path=f"{root}{_PATH}",
    )
    response.headers.update(NO_STORE)
    return response


@router.get(f"{_PATH}/setup")
async def setup(
    request: Request, settings: SettingsDep, state: str | None = None
) -> RedirectResponse:
    """The App's Setup URL: GitHub's return from its install page. Only the `state` is read, and
    only a flow this browser started goes on to the sign-in, whose callback checks everything
    again. An install begun on GitHub itself has no flow, and goes to the dashboard unremarked."""
    _require_available(settings)
    root = app_root(request)
    if FLOW_COOKIE not in request.cookies:
        # Installed or changed on GitHub itself: there is no sign-in here to report on.
        return RedirectResponse(f"{root}/", status_code=status.HTTP_302_FOUND)
    flow = _flow_for(request, settings, state)
    if flow is None:
        return _back(root, f"{root}/", "retry", ended=False)
    response = RedirectResponse(_authorize_url(flow, settings), status_code=status.HTTP_302_FOUND)
    response.headers.update(NO_STORE)
    return response


@router.get(f"{_PATH}/callback")
async def callback(
    request: Request,
    settings: SettingsDep,
    account_sessions: AccountSessionsDep,
    http: GitHubAppHttpDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Whatever else GitHub, or anyone, puts in the query is not read: an `installation_id` here
    is the browser's word."""
    _require_available(settings)
    root = app_root(request)
    flow = _flow_for(request, settings, state)
    if flow is None:
        # A link anyone can make must not end the sign-in this browser is in the middle of.
        return _back(root, f"{root}/", "retry", ended=False)
    # Checked again, as the sign-in's `next` is: the cookie is ours, but the browser sent it.
    target = local_path(flow.next, root) or f"{root}/"
    if error or not code:
        return _back(root, target, "denied")
    async with account_sessions() as session:
        if not await _still_theirs(request, session, settings, flow):
            return _back(root, target, "refused")
    try:
        result = await service.read_sign_in(
            http,
            settings.github_app,
            code=code,
            redirect_uri=_redirect_uri(settings),
            verifier=flow.verifier,
        )
    except service.SignInFailed as exc:
        log.warning("a GitHub App sign-in failed: %s", exc)
        return _back(root, target, "failed")
    async with account_sessions() as session:
        person = await _still_theirs(request, session, settings, flow)
        if person is None:
            return _back(root, target, "refused")
        await service.store_proof(session, person, flow.organization_id, result)
    return _back(root, target, "connected")


async def _still_theirs(
    request: Request, session: AsyncSession, settings: Settings, flow: _Flow
) -> Person | None:
    """The person who started the flow, in the session they started it in, while their role in
    the organization still holds `projects:manage`."""
    person = await _person(request, session, settings)
    if person is None or person.user_id != flow.user_id:
        return None
    if not hmac.compare_digest(person.session_key, flow.session_key):
        return None
    if not await service.may_manage(session, person, flow.organization_id):
        return None
    return person


@org_router.get("/github-app", response_model=GitHubAppOut)
@needs(Permission.PROJECTS_MANAGE)
async def get_github_app(
    session: SessionDep,
    settings: SettingsDep,
    organization: OrganizationDep,
    person: DashboardPersonDep,
) -> GitHubAppOut:
    """What this person's own sign-in proved, in this session. The API token has none."""
    if person is None:
        raise ServiceForbidden("Sign in to the dashboard to use the Factorial GitHub App.")
    if not service.available(settings):
        return GitHubAppOut(available=False)
    shown: dict[str, Any] = {"available": True, "slug": settings.github_app.slug}
    proof = await service.unexpired_proof(session, person, organization.id)
    if proof is None:
        return GitHubAppOut(**shown)
    return GitHubAppOut(
        **shown,
        login=proof.login,
        repositories=[ProvenRepositoryOut.model_validate(entry) for entry in proof.repositories],
        truncated=proof.truncated,
        expires_at=proof.expires_at,
    )
