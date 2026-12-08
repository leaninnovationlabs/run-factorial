"""The sign-in to the deployment's GitHub App, the proof it leaves, and saving a project on it:
the boundary between customers of one App. GitHub is a transport that answers as it does; nothing
here reaches the network."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from githubkit.exception import RequestError
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.access import MEMBER, OWNER
from orchestrator.api.deps import account_sessions_dependency, connection_client_dependency
from orchestrator.api.main import create_site
from orchestrator.api.routes import auth as auth_routes
from orchestrator.api.routes import github_app as routes
from orchestrator.api.routes.github_app import FLOW_COOKIE, github_app_http_dependency
from orchestrator.api.services import github_app as service
from orchestrator.api.services.github_app import ProvenRepository, SignInResult, session_key
from orchestrator.api.services.organizations import default_organization_id
from orchestrator.api.sessions import SESSION_COOKIE, mint_session
from orchestrator.db.models import (
    AppUser,
    GitHubRepoProof,
    Organization,
    OrganizationMember,
    Project,
    Role,
    TicketSource,
    TicketSourceKind,
)
from orchestrator.github import connection as connection_mod
from orchestrator.github.connection import (
    CONNECTION_SECRETS,
    PRIVATE_KEY_SECRET,
    TOKEN_SECRET,
    WEBHOOK_SECRET,
    GitHubConnection,
    connection_for_project,
)
from orchestrator.github.errors import RepositoryNotProven, TokenScopeNotGranted
from orchestrator.secrets import store
from orchestrator.settings import AuthSettings, GitHubAppSettings, MailSettings, Settings
from tests.api_harness import TOKEN, build_app, client_for, make_settings, seed_project
from tests.members import ensure_member
from tests.test_github_connection_routes import KEY
from tests.test_github_factorial_mode import APP, _client, pem

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("master_key"),
    pytest.mark.asyncio(loop_scope="session"),
]

__all__ = ["pem"]

DASH = "https://dash.example.test"
USER_TOKEN = "ghu_the-user-token"
CALLBACK = f"{DASH}/factorial/auth/github-app/callback"


def _settings(app: GitHubAppSettings = APP, **auth: Any) -> Settings:
    auth.setdefault("external_url", DASH)
    return make_settings(auth=AuthSettings(**auth)).model_copy(update={"github_app": app})


SETTINGS = _settings()


def test_no_api_token_means_no_sign_in() -> None:
    """The flow cookie is signed with a key from the API token: without one every return fails."""
    assert service.available(SETTINGS)
    assert not service.available(SETTINGS.model_copy(update={"api_token": SecretStr("")}))


@pytest.fixture(autouse=True)
def _deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_github_factorial_mode import _settings as global_settings

    monkeypatch.setattr(connection_mod, "get_settings", lambda: global_settings(APP))


# --- GitHub ---------------------------------------------------------------------------------


def _repo(repo_id: int, full_name: str, **permissions: bool) -> dict[str, Any]:
    return {
        "id": repo_id,
        "full_name": full_name,
        "permissions": {"admin": True, "push": True, **permissions},
    }


def _installation(installation: int, login: str, **changed: Any) -> dict[str, Any]:
    return {
        "id": installation,
        "app_id": int(APP.app_id),
        "account": {"login": login},
        "suspended_at": None,
        **changed,
    }


class GitHub:
    def __init__(self) -> None:
        self.login = "octocat"
        self.installations: list[dict[str, Any]] = [_installation(7, "Acme")]
        self.repositories: dict[int, list[dict[str, Any]]] = {7: [_repo(101, "Acme/Widgets")]}
        self.exchange: Any = {"access_token": USER_TOKEN, "token_type": "bearer"}
        self.status: dict[str, int] = {}
        self.page_size: int | None = None
        self.on_list: Callable[[], Awaitable[None]] | None = None
        self.requests: list[httpx.Request] = []

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = await self._answer(request)
        status = self.status.get(request.url.path)
        if status is None:
            return answer
        # The same body: only the status says that it is no answer.
        return httpx.Response(
            status, headers={"location": "https://evil.test/"}, content=answer.content
        )

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "github.com":
            assert path == "/login/oauth/access_token" and request.method == "POST"
            return httpx.Response(200, json=self.exchange)
        assert request.url.host == "api.github.com"
        if request.method == "DELETE":
            assert path == f"/applications/{APP.client_id}/token"
            return httpx.Response(204)
        assert request.headers["authorization"] == f"Bearer {USER_TOKEN}"
        if path == "/user":
            return httpx.Response(200, json={"login": self.login})
        if self.on_list is not None:
            await self.on_list()
        if path == "/user/installations":
            return self._page(request, "installations", self.installations)
        found = path.removeprefix("/user/installations/").removesuffix("/repositories")
        return self._page(request, "repositories", self.repositories.get(int(found), []))

    def _page(self, request: httpx.Request, key: str, rows: list[dict[str, Any]]) -> httpx.Response:
        size = self.page_size or int(request.url.params["per_page"])
        start = (int(request.url.params["page"]) - 1) * size
        return httpx.Response(
            200, json={"total_count": len(rows), key: rows[start : start + size]}
        )


# --- people ---------------------------------------------------------------------------------


@dataclass
class Person:
    email: str
    cookie: str
    user_id: int

    @property
    def cookies(self) -> dict[str, str]:
        return {SESSION_COOKIE: self.cookie}


def _cookie(email: str, *, epoch: int = 0, age: int = 0, verified: bool = True) -> str:
    return mint_session(
        email,
        verified=verified,
        api_token=TOKEN,
        now=datetime.now(UTC) - timedelta(seconds=age),
        max_age=86400,
        epoch=epoch,
    )


async def _join(
    session: AsyncSession, *, role: str = OWNER, organization_id: int | None = None
) -> Person:
    email = f"p-{uuid4().hex[:10]}@example.com"
    await ensure_member(session, email, role=role, organization_id=organization_id)
    user_id = await session.scalar(select(AppUser.id).where(AppUser.email == email))
    assert user_id is not None
    return Person(email, _cookie(email), user_id)


@pytest.fixture
async def person(async_session: AsyncSession) -> Person:
    return await _join(async_session)


async def _organization(session: AsyncSession) -> Organization:
    slug = f"org-{uuid4().hex[:8]}"
    organization = Organization(slug=slug, name=slug, updated_by="test")
    session.add(organization)
    await session.flush()
    return organization


@pytest.fixture
def github() -> GitHub:
    return GitHub()


def _app(
    session: AsyncSession, github: GitHub, settings: Settings = SETTINGS
) -> FastAPI:
    app = build_app(settings, session)

    async def http() -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(github), follow_redirects=True
        ) as client:
            yield client

    app.dependency_overrides[github_app_http_dependency] = http
    return app


@asynccontextmanager
async def _browser(app: FastAPI, person: Person | None) -> AsyncIterator[AsyncClient]:
    async with client_for(app, base_url=DASH) as client:
        if person is not None:
            client.cookies.set(SESSION_COOKIE, person.cookie)
        yield client


async def _start(client: AsyncClient, **params: str) -> Response:
    return await client.get("/auth/github-app/start", params={"org": "default", **params})


def _state(response: Response) -> str:
    assert response.status_code == 302, response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


async def _finish(client: AsyncClient, state: str, **params: str) -> Response:
    return await client.get(
        "/auth/github-app/callback", params={"code": "the-code", "state": state, **params}
    )


def _outcome(response: Response) -> str:
    assert response.status_code == 302, response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["github_app"][0]


async def _sign_in(client: AsyncClient, **params: str) -> str:
    return _outcome(await _finish(client, _state(await _start(client, **params))))


async def _proofs(session: AsyncSession, person: Person) -> list[GitHubRepoProof]:
    found = await session.execute(
        select(GitHubRepoProof)
        .where(GitHubRepoProof.user_id == person.user_id)
        .execution_options(populate_existing=True)
    )
    return list(found.scalars())


# --- start ----------------------------------------------------------------------------------


async def test_start_sends_the_person_to_github_with_pkce_and_a_configured_callback(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        response = await client.get(
            "/auth/github-app/start",
            params={"org": "default"},
            headers={"Host": "evil.test", "X-Forwarded-Host": "evil.test"},
        )
    target = urlsplit(response.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == service.AUTHORIZE_URL
    query = dict(parse_qsl(target.query))
    assert query["redirect_uri"] == CALLBACK
    assert query["client_id"] == APP.client_id
    assert query["code_challenge_method"] == "S256" and len(query["code_challenge"]) == 43
    assert query["prompt"] == "select_account"
    assert "scope" not in query
    cookie = response.headers["set-cookie"]
    for attribute in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age=600", "/auth/github-app"):
        assert attribute in cookie
    assert response.headers["cache-control"] == "no-store"
    assert "client-shared" not in str(response.headers) and github.requests == []


@pytest.mark.parametrize(
    "settings", [_settings(GitHubAppSettings()), _settings(external_url=""), make_settings()]
)
async def test_the_sign_in_needs_the_app_and_an_external_url(
    async_session: AsyncSession, person: Person, github: GitHub, settings: Settings
) -> None:
    async with _browser(_app(async_session, github, settings), person) as client:
        assert (await _start(client)).status_code == 404
        assert (await _finish(client, "s")).status_code == 404
        shown = await client.get("/api/orgs/default/github-app")
    assert shown.json()["available"] is False


async def test_start_takes_a_standing_session_and_not_the_api_token(
    async_session: AsyncSession, person: Person, github: GitHub, auth: dict[str, str]
) -> None:
    app = _app(async_session, github)
    async with _browser(app, None) as client:
        bearer = await client.get(
            "/auth/github-app/start?org=default&next=/projects/4", headers=auth
        )
    assert _outcome(bearer) == "retry"
    assert urlsplit(bearer.headers["location"]).path == "/projects/4"
    assert "set-cookie" not in bearer.headers
    for cookie in (_cookie(person.email, epoch=3), _cookie("ghost@example.com"), "junk"):
        async with _browser(app, replace(person, cookie=cookie)) as client:
            assert _outcome(await _start(client)) == "retry"
    async with _browser(app, None) as client:
        away = await _start(client, next="//evil.test/x")
    assert urlsplit(away.headers["location"]).netloc == ""
    assert not urlsplit(away.headers["location"]).path.startswith("//")


async def test_an_unverified_session_starts_nothing_where_mail_is_configured(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    unverified = replace(person, cookie=_cookie(person.email, verified=False))
    mail = MailSettings(smtp_host="smtp.test", from_address="f@example.com")
    mailed = SETTINGS.model_copy(update={"mail": mail})
    async with _browser(_app(async_session, github, mailed), unverified) as client:
        assert _outcome(await _start(client)) == "retry"
    async with _browser(_app(async_session, github), unverified) as client:
        assert (await _start(client)).status_code == 302


async def test_start_needs_projects_manage_in_the_organization_it_names(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    other = await _organization(async_session)
    member = await _join(async_session, role=MEMBER)
    app = _app(async_session, github)
    async with _browser(app, member) as client:
        assert _outcome(await _start(client)) == "refused"
    async with _browser(app, person) as client:
        assert _outcome(await _start(client, org=other.slug)) == "refused"
        assert _outcome(await _start(client, org="no-such-org")) == "refused"
        assert (await _start(client, org="a\x00")).status_code == 422


# --- the callback ---------------------------------------------------------------------------


async def test_a_sign_in_proves_the_administered_repositories_and_drops_the_token(
    async_session: AsyncSession, person: Person, github: GitHub, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    github.repositories[7].append(_repo(102, "Acme/read-only", admin=False))
    async with _browser(_app(async_session, github), person) as client:
        started = await _start(client, next="/projects/4?tab=git#source")
        finished = await _finish(client, _state(started), installation_id="666")
        shown = await client.get("/api/orgs/default/github-app")
    assert finished.headers["location"] == "/projects/4?tab=git&github_app=connected#source"
    assert 'sf_github_app=""' in finished.headers["set-cookie"]

    (proof,) = await _proofs(async_session, person)
    assert proof.organization_id == await default_organization_id(async_session)
    assert proof.session_key == session_key(person.cookie)
    assert proof.github_login == "octocat" and proof.truncated is False
    assert proof.repositories == [
        {"id": 101, "full_name": "Acme/Widgets", "installation_id": 7}
    ]
    left = await async_session.scalar(
        text("SELECT extract(epoch FROM expires_at - clock_timestamp()) FROM github_repo_proof "
             "WHERE id = :id").bindparams(id=proof.id)
    )
    assert left is not None and 560 < left <= 600
    body = shown.json()
    assert body["available"] is True and body["slug"] == "run-factorial"
    assert body["login"] == "octocat"
    assert body["repositories"] == [{"id": 101, "full_name": "Acme/Widgets"}]

    exchange = github.requests[0]
    sent = dict(parse_qsl(exchange.content.decode()))
    assert sent["client_id"] == APP.client_id and sent["client_secret"] == "client-shared"
    assert sent["code"] == "the-code" and sent["redirect_uri"] == CALLBACK
    challenge = parse_qs(urlsplit(started.headers["location"]).query)["code_challenge"][0]
    assert routes.pkce_challenge(sent["code_verifier"]) == challenge
    # The last call gives the token back.
    revoke = github.requests[-1]
    assert revoke.method == "DELETE" and json.loads(revoke.content) == {"access_token": USER_TOKEN}
    # Without the test browser's own request lines, which name the callback's query.
    logged = "\n".join(m for m in caplog.messages if DASH not in m)
    assert "https://api.github.com/user" in logged
    for hidden in (USER_TOKEN, "client-shared", "the-code"):
        assert hidden not in logged
        assert hidden not in finished.headers["location"] + shown.text
        assert hidden not in json.dumps(proof.repositories)
    assert "666" not in " ".join(github.paths())


async def test_an_install_first_goes_on_to_the_sign_in_under_the_same_flow(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        started = await _start(client, next="/projects/4", install="true")
        target = urlsplit(started.headers["location"])
        assert f"{target.scheme}://{target.netloc}{target.path}" == (
            "https://github.com/apps/run-factorial/installations/new"
        )
        state = _state(started)
        setup = await client.get(
            "/auth/github-app/setup",
            params={"installation_id": "666", "setup_action": "install", "state": state},
        )
        authorize = urlsplit(setup.headers["location"])
        assert f"{authorize.scheme}://{authorize.netloc}{authorize.path}" == service.AUTHORIZE_URL
        assert _state(setup) == state
        assert "set-cookie" not in setup.headers and setup.headers["cache-control"] == "no-store"
        assert _outcome(await _finish(client, state)) == "connected"
    sent = dict(parse_qsl(github.requests[0].content.decode()))
    challenge = parse_qs(authorize.query)["code_challenge"][0]
    assert routes.pkce_challenge(sent["code_verifier"]) == challenge
    assert len(await _proofs(async_session, person)) == 1


@pytest.mark.parametrize("given", [None, "", "other"])
async def test_a_setup_return_without_this_browser_s_flow_signs_in_no_one(
    async_session: AsyncSession, person: Person, github: GitHub, given: str | None
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        unstarted = await client.get("/auth/github-app/setup", params={"state": "x"})
        assert unstarted.headers["location"] == "/"
        await _start(client, install="true")
        params = {} if given is None else {"state": given}
        wrong = await client.get("/auth/github-app/setup", params=params)
        assert _outcome(wrong) == "retry" and "set-cookie" not in wrong.headers
    assert github.requests == []


@pytest.mark.parametrize("given", ["", "other", "é"])
async def test_a_state_that_is_not_this_browser_s_proves_nothing(
    async_session: AsyncSession, person: Person, github: GitHub, given: str
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        await _start(client, next="/projects/4")
        assert _outcome(await _finish(client, given)) == "retry"
        missing = await client.get("/auth/github-app/callback", params={"code": "c"})
        assert _outcome(missing) == "retry"
        assert missing.headers["location"] == "/?github_app=retry"
        # Nor does it end the sign-in the browser is in the middle of.
        assert "set-cookie" not in missing.headers and client.cookies.get(FLOW_COOKIE)
    assert github.requests == [] and await _proofs(async_session, person) == []


async def test_a_callback_in_another_browser_proves_nothing_to_either_person(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    """The attacker starts, and a victim's click, or GitHub's own redirect, completes it."""
    victim = await _join(async_session)
    app = _app(async_session, github)
    async with _browser(app, person) as attacker, _browser(app, victim) as browser:
        state = _state(await _start(attacker))
        assert _outcome(await _finish(browser, state)) == "retry"
        # The attacker's own cookie, planted from a neighbouring host.
        browser.cookies.set(FLOW_COOKIE, attacker.cookies[FLOW_COOKIE])
        assert _outcome(await _finish(browser, state)) == "refused"
    assert github.requests == []
    assert await _proofs(async_session, person) == [] == await _proofs(async_session, victim)


async def test_another_session_of_the_same_person_completes_nothing(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    app = _app(async_session, github)
    async with _browser(app, person) as client:
        state = _state(await _start(client))
        client.cookies.set(SESSION_COOKIE, _cookie(person.email, age=5))
        assert _outcome(await _finish(client, state)) == "refused"
    assert github.requests == []


async def _flow(client: AsyncClient) -> routes._Flow:  # pyright: ignore[reportPrivateUsage]
    flow = routes._unpacked(client.cookies[FLOW_COOKIE], SETTINGS)  # pyright: ignore[reportPrivateUsage]
    assert flow is not None
    return flow


def _plant(client: AsyncClient, cookie: str) -> None:
    client.cookies.delete(FLOW_COOKIE)
    client.cookies.set(FLOW_COOKIE, cookie)


async def test_the_flow_cookie_is_signed_bound_and_expires(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    packed = routes._packed  # pyright: ignore[reportPrivateUsage]
    async with _browser(_app(async_session, github), person) as client:
        state = _state(await _start(client))
        flow = await _flow(client)
        forged = packed(flow, _settings().model_copy(update={"api_token": SecretStr("other")}))
        past = packed(replace(flow, expires=int(datetime.now(UTC).timestamp()) - 1), SETTINGS)
        for shape in ({"state": "s"}, {**asdict(flow), "more": 1}, [], None):
            older = base64.urlsafe_b64encode(json.dumps(shape).encode()).decode().rstrip("=")
            signed = f"{older}.{routes._sign(older, SETTINGS)}"  # pyright: ignore[reportPrivateUsage]
            assert routes._unpacked(signed, SETTINGS) is None  # pyright: ignore[reportPrivateUsage]
        for cookie in (forged, past, "junk", "a.b", "é.b", packed(flow, SETTINGS)[:-1]):
            assert routes._unpacked(cookie, SETTINGS) is None  # pyright: ignore[reportPrivateUsage]
        for cookie in (forged, past, "junk"):
            _plant(client, cookie)
            assert _outcome(await _finish(client, state)) == "retry"
        # An account remade under the same email is another person.
        _plant(client, packed(replace(flow, user_id=flow.user_id + 1), SETTINGS))
        assert _outcome(await _finish(client, state)) == "refused"
    unset = SETTINGS.model_copy(update={"api_token": SecretStr("")})
    assert routes._unpacked(packed(flow, unset), unset) is None  # pyright: ignore[reportPrivateUsage]
    assert github.requests == []


@pytest.mark.parametrize("when", ["before", "during"])
@pytest.mark.parametrize("loss", ["demoted", "removed", "signed-out-everywhere", "deleted"])
async def test_the_callback_asks_the_session_and_the_role_again(
    async_session: AsyncSession, person: Person, github: GitHub, when: str, loss: str
) -> None:
    async def lose() -> None:
        github.on_list = None
        await _lose(async_session, person, loss)

    async with _browser(_app(async_session, github), person) as client:
        state = _state(await _start(client))
        if when == "before":
            await lose()
        else:
            github.on_list = lose
        assert _outcome(await _finish(client, state)) == "refused"
    assert await _proofs(async_session, person) == []
    assert (github.requests == []) == (when == "before")


async def _lose(session: AsyncSession, person: Person, loss: str) -> None:
    membership = OrganizationMember.user_id == person.user_id
    match loss:
        case "demoted":
            role = await session.scalar(
                select(Role.id).where(Role.key == MEMBER, Role.organization_id.is_(None))
            )
            await session.execute(
                update(OrganizationMember).where(membership).values(role_id=role)
            )
        case "removed":
            await session.execute(delete(OrganizationMember).where(membership))
        case "deleted":
            await session.execute(delete(AppUser).where(AppUser.id == person.user_id))
        case _:
            await session.execute(
                update(AppUser).where(AppUser.id == person.user_id).values(session_epoch=1)
            )


async def test_a_person_who_declines_comes_back_with_no_proof(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        state = _state(await _start(client, next="/projects/4"))
        declined = await _finish(client, state, error="access_denied")
        assert declined.headers["location"] == "/projects/4?github_app=denied"
    assert github.requests == []


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/login/oauth/access_token", 500),
        ("/login/oauth/access_token", 302),
        ("/user", 401),
        ("/user", 302),
        ("/user/installations", 403),
        ("/user/installations", 500),
        ("/user/installations/7/repositories", 500),
    ],
)
async def test_a_failed_read_proves_nothing_and_still_gives_the_token_back(
    async_session: AsyncSession, person: Person, github: GitHub, path: str, status: int
) -> None:
    github.status[path] = status
    async with _browser(_app(async_session, github), person) as client:
        assert await _sign_in(client) == "failed"
    assert await _proofs(async_session, person) == []
    assert all(r.url.host != "evil.test" for r in github.requests)
    exchanged = path != "/login/oauth/access_token"
    assert any(r.method == "DELETE" for r in github.requests) == exchanged


@pytest.mark.parametrize(
    "answer",
    [
        {"error": "bad_verification_code", "error_description": "expired"},
        {"error": "x", "access_token": USER_TOKEN},
        {"access_token": ""},
        {"access_token": 7},
        {},
        [],
    ],
)
async def test_github_refuses_a_code_with_a_200(
    async_session: AsyncSession, person: Person, github: GitHub, answer: Any
) -> None:
    github.exchange = answer
    async with _browser(_app(async_session, github), person) as client:
        assert await _sign_in(client) == "failed"
    assert github.paths() == ["POST /login/oauth/access_token"]


async def test_an_unreachable_github_and_a_failed_revoke(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("no", request=request)

    app = _app(async_session, github)
    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as http:
        with pytest.raises(service.SignInFailed):
            await service.read_sign_in(http, APP, code="c", redirect_uri="r", verifier="v")
    github.status[f"/applications/{APP.client_id}/token"] = 500
    async with _browser(app, person) as client:
        assert await _sign_in(client) == "connected"

    async def revoke_down(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            raise httpx.ConnectTimeout("no", request=request)
        return await github(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(revoke_down)) as http:
        read = await service.read_sign_in(http, APP, code="c", redirect_uri="r", verifier="v")
    assert read.login == "octocat"


async def test_a_github_that_hangs_ends_the_sign_in_and_still_revokes(
    github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each call has its own timeout, so only a bound on the whole read keeps the callback inside
    a load balancer's idle timeout."""

    async def hang() -> None:
        await asyncio.sleep(10)

    github.on_list = hang
    monkeypatch.setattr(service, "MAX_TOTAL_SECONDS", 0.05)
    with pytest.raises(service.SignInFailed, match="took too long"):
        await _read(github)
    assert github.paths()[-1] == f"DELETE /applications/{APP.client_id}/token"


# --- what counts as proved ------------------------------------------------------------------


async def _read(github: GitHub) -> SignInResult:
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as http:
        return await service.read_sign_in(http, APP, code="c", redirect_uri="r", verifier="v")


async def test_only_this_app_s_live_installations_count(github: GitHub) -> None:
    github.installations = [
        _installation(7, "Acme"),
        _installation(8, "Other", app_id=99),
        _installation(9, "Paused", suspended_at="2026-01-01T00:00:00Z"),
        _installation(10, "NoAccount", account=None),
        _installation(True, "Odd"),
    ]
    found = await _read(github)
    assert [entry.id for entry in found.repositories] == [101]
    asked = [path for path in github.paths() if path.endswith("/repositories")]
    assert asked == ["GET /user/installations/7/repositories"]


async def test_only_administered_repositories_of_the_installation_s_account_count(
    github: GitHub,
) -> None:
    github.repositories[7] = [
        _repo(1, "Acme/admin"),
        _repo(2, "Acme/pusher", admin=False),
        {"id": 3, "full_name": "Acme/unsaid"},
        {"id": 4, "full_name": "Acme/odd", "permissions": {"admin": "true"}},
        {"id": 5, "full_name": "Acme/null", "permissions": None},
        _repo(6, "victim/private"),
        {**_repo(7, "Acme/x"), "id": "7"},
        {**_repo(8, "Acme/x"), "id": True},
        _repo(9, "Acme/../victim/x"),
        _repo(10, "Acme"),
    ]
    assert [entry.full_name for entry in (await _read(github)).repositories] == ["Acme/admin"]


async def test_every_page_is_read(github: GitHub) -> None:
    github.installations = [_installation(n, f"Org{n}") for n in range(1, 4)]
    github.repositories = {
        n: [_repo(n * 1000 + i, f"Org{n}/r{i}") for i in range(250)] for n in range(1, 4)
    }
    found = await _read(github)
    assert len(found.repositories) == 750 and found.truncated is False
    # A page GitHub left short is not the last one.
    github.page_size = 90
    assert len((await _read(github)).repositories) == 750


@pytest.mark.parametrize("bound", ["MAX_PAGES", "MAX_REPOSITORIES", "MAX_SECONDS"])
async def test_a_bounded_read_says_so(
    github: GitHub, monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    github.repositories[7] = [_repo(i, f"Acme/r{i}") for i in range(1, 251)]
    limit = {"MAX_PAGES": 2, "MAX_REPOSITORIES": 100, "MAX_SECONDS": -1.0}[bound]
    monkeypatch.setattr(service, bound, limit)
    found = await _read(github)
    assert found.truncated is True
    assert len(found.repositories) == (0 if bound == "MAX_SECONDS" else 100)


async def test_one_account_s_own_rule_leaves_the_others_standing(github: GitHub) -> None:
    github.installations = [_installation(8, "Sso"), _installation(7, "Acme")]
    github.status["/user/installations/8/repositories"] = 403
    found = await _read(github)
    assert [entry.id for entry in found.repositories] == [101] and found.truncated is True


# --- the way back ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["https://evil.test/", "//evil.test/", "/\\evil.test", "javascript:alert(1)", "/a\tb", "evil"],
)
async def test_the_way_back_stays_on_this_origin(
    async_session: AsyncSession, person: Person, github: GitHub, target: str
) -> None:
    async with _browser(_app(async_session, github), person) as client:
        state = _state(await _start(client, next=target))
        finished = await _finish(client, state)
        assert finished.headers["location"] == "/?github_app=connected"
        # A signed cookie with another target is refused its target, too.
        state = _state(await _start(client))
        flow = replace(await _flow(client), next=target)
        _plant(client, routes._packed(flow, SETTINGS))  # pyright: ignore[reportPrivateUsage]
        assert (await _finish(client, state)).headers["location"] == "/?github_app=connected"


async def test_under_the_app_s_prefix_the_cookie_and_the_way_back_stay_there(
    async_session: AsyncSession, person: Person, github: GitHub
) -> None:
    site = create_site(_app(async_session, github))
    async with AsyncClient(transport=ASGITransport(app=site), base_url=DASH) as client:
        client.cookies.set(SESSION_COOKIE, person.cookie)
        started = await client.get("/factorial/auth/github-app/start?org=default&next=/elsewhere")
        assert "Path=/factorial/auth/github-app;" in started.headers["set-cookie"]
        finished = await client.get(
            urlsplit(CALLBACK).path, params={"code": "c", "state": _state(started)}
        )
    assert finished.headers["location"] == "/factorial/?github_app=connected"


# --- the proof ------------------------------------------------------------------------------


async def _prove(
    session: AsyncSession,
    person: Person,
    *repositories: ProvenRepository,
    organization_id: int | None = None,
    **changed: Any,
) -> None:
    organization_id = organization_id or await default_organization_id(session)
    await service.store_proof(
        session,
        _service_person(person),
        organization_id,
        SignInResult("octocat", repositories, False),
    )
    if changed:
        await session.execute(
            update(GitHubRepoProof)
            .where(
                GitHubRepoProof.user_id == person.user_id,
                GitHubRepoProof.organization_id == organization_id,
            )
            .values(**changed)
        )


def _service_person(person: Person) -> service.Person:
    return service.Person(
        user_id=person.user_id,
        email=person.email,
        verified=True,
        epoch=0,
        expires=int(datetime.now(UTC).timestamp()) + 3600,
        session_key=session_key(person.cookie),
    )


async def test_a_second_sign_in_replaces_the_first_and_clears_expired_rows(
    async_session: AsyncSession, person: Person
) -> None:
    other = await _organization(async_session)
    past = datetime.now(UTC) - timedelta(minutes=1)
    stranger = await _join(async_session)
    await _prove(async_session, stranger, expires_at=past)
    await _prove(async_session, person, ProvenRepository(1, "a/b", 1), organization_id=other.id)
    await _prove(async_session, person, ProvenRepository(1, "a/b", 1), session_key="old")
    await _prove(async_session, person, ProvenRepository(2, "a/c", 1))
    rows = {row.organization_id: row for row in await _proofs(async_session, person)}
    default = rows[await default_organization_id(async_session)]
    assert len(rows) == 2 and [entry["id"] for entry in default.repositories] == [2]
    assert default.session_key == session_key(person.cookie)
    assert await _proofs(async_session, stranger) == []


async def test_two_sign_ins_over_expired_proofs_never_wait_on_each_other(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each pauses after its first statement, the first while a third party holds its own row: a
    cleanup that ran first would hold the other's row while writing its own."""
    past = datetime.now(UTC) - timedelta(minutes=1)
    async with maker() as session:
        people = [await _join(session), await _join(session)]
        for person in people:
            await _prove(session, person)
        # Together, at the end: a second sign-in cleans up the first's expired row.
        await session.execute(
            update(GitHubRepoProof)
            .where(GitHubRepoProof.user_id.in_([person.user_id for person in people]))
            .values(expires_at=past)
        )
        await session.commit()
        organization_id = await default_organization_id(session)
    go = asyncio.Event()

    async def sign_in(person: Person, first: asyncio.Event) -> None:
        async with maker() as session:
            real = session.execute
            count = 0

            async def execute(*args: Any, **kwargs: Any) -> Any:
                nonlocal count
                found = await real(*args, **kwargs)
                count += 1
                if count == 1:
                    first.set()
                    await go.wait()
                return found

            monkeypatch.setattr(session, "execute", execute)
            result = SignInResult("octocat", (), False)
            await service.store_proof(session, _service_person(person), organization_id, result)
            await session.commit()

    async def reached(event: asyncio.Event) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=1)

    holder = maker()
    events = [asyncio.Event(), asyncio.Event()]
    try:
        await holder.execute(
            select(GitHubRepoProof.id)
            .where(GitHubRepoProof.user_id == people[0].user_id)
            .with_for_update()
        )
        tasks = [asyncio.create_task(sign_in(people[0], events[0]))]
        await reached(events[0])
        await holder.rollback()
        tasks.append(asyncio.create_task(sign_in(people[1], events[1])))
        await reached(events[1])
        go.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=20)
    finally:
        go.set()
        await holder.close()


@pytest.mark.parametrize("method", ["POST", "GET"])
async def test_an_ordinary_sign_out_drops_the_session_s_own_proof(
    async_session: AsyncSession, person: Person, github: GitHub, method: str
) -> None:
    other = await _join(async_session)
    await _prove(async_session, person, ProvenRepository(1, "a/b", 1))
    await _prove(async_session, other, ProvenRepository(1, "a/b", 1))
    async with _browser(_app(async_session, github), person) as client:
        assert (await client.request(method, "/auth/logout")).status_code in (204, 302)
    assert await _proofs(async_session, person) == []
    assert len(await _proofs(async_session, other)) == 1


async def test_a_sign_out_stands_when_the_proof_cannot_be_dropped(
    person: Person, github: GitHub
) -> None:
    app = build_app(SETTINGS, None)
    async with _browser(app, person) as client:
        left = await client.post("/auth/logout")
    assert left.status_code == 204 and "sf_session=" in left.headers["set-cookie"]


@pytest.mark.parametrize("hangs", ["enter", "exit"])
@pytest.mark.parametrize("method", ["POST", "GET"])
async def test_a_sign_out_never_waits_on_the_database(
    async_session: AsyncSession,
    person: Person,
    github: GitHub,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    hangs: str,
) -> None:
    """Neither for a connection nor for closing one, which ignores cancellation here as a stuck
    driver does."""
    release = asyncio.Event()

    async def hang() -> None:
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()

    @asynccontextmanager
    async def stuck() -> AsyncIterator[AsyncSession]:
        if hangs == "enter":
            await hang()
        yield async_session
        await hang()

    assert auth_routes._FORGET_SECONDS <= 2  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(auth_routes, "_FORGET_SECONDS", 0.05)
    held = auth_routes._forgetting  # pyright: ignore[reportPrivateUsage]
    app = build_app(SETTINGS, None)
    app.dependency_overrides[account_sessions_dependency] = lambda: stuck
    async with _browser(app, person) as client:
        asked = asyncio.create_task(client.request(method, "/auth/logout"))
        done, _ = await asyncio.wait({asked}, timeout=5)
        left_running = list(held)
        release.set()
        await asyncio.wait({asked, *left_running}, timeout=5)
    assert done, "the sign-out waited"
    left = asked.result()
    assert left.status_code in (204, 302) and "sf_session=" in left.headers["set-cookie"]
    assert len(left_running) == 1 and not held


async def test_the_list_is_the_caller_s_own_for_this_organization_and_session(
    async_session: AsyncSession, person: Person, github: GitHub, auth: dict[str, str]
) -> None:
    other = await _organization(async_session)
    await ensure_member(async_session, person.email, organization_id=other.id)
    stranger, member = await _join(async_session), await _join(async_session, role=MEMBER)
    await _prove(async_session, person, ProvenRepository(1, "acme/a", 1))
    app = _app(async_session, github)

    async def seen(
        who: Person, org: str = "default", headers: dict[str, str] | None = None
    ) -> Response:
        async with _browser(app, who) as client:
            return await client.get(f"/api/orgs/{org}/github-app", headers=headers)

    assert (await seen(person)).json()["login"] == "octocat"
    elsewhere = replace(person, cookie=_cookie(person.email, age=5))
    for answer in (
        await seen(stranger),
        await seen(elsewhere),
        await seen(person, other.slug),
    ):
        assert answer.status_code == 200
        assert answer.json()["login"] is None and answer.json()["repositories"] == []
    assert (await seen(member)).status_code == 403
    assert (await seen(stranger, other.slug)).status_code == 404
    # The API token, alone and beside the session.
    async with _browser(app, None) as client:
        assert (await client.get("/api/orgs/default/github-app", headers=auth)).status_code == 403
    assert (await seen(person, headers=auth)).status_code == 403
    await async_session.execute(
        update(GitHubRepoProof).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    assert (await seen(person)).json()["login"] is None


# --- saving ---------------------------------------------------------------------------------


class FakeClient:
    """`GitHubClient` for a save: records the connection it is asked about, then `hook` runs."""

    def __init__(self) -> None:
        self.connections: list[GitHubConnection] = []
        self.hook: Callable[[], Awaitable[None]] | None = None

    def __call__(self, connection: GitHubConnection) -> FakeClient:
        self.connections.append(connection)
        return self

    async def confirm_repositories(self) -> None:
        if self.hook is not None:
            await self.hook()


@dataclass
class Saving:
    session: AsyncSession
    app: FastAPI
    client: FakeClient
    person: Person
    project: Project

    def __post_init__(self) -> None:
        self.chosen = self.project.github_repo

    async def put(
        self,
        person: Person | None = None,
        *,
        headers: dict[str, str] | None = None,
        project: Project | None = None,
        **body: Any,
    ) -> Response:
        # What the person chose, as the test's project stands: a moved repository is not chosen.
        sent = {"mode": "factorial", "repository": self.chosen, **body}
        if sent["mode"] != "factorial":
            del sent["repository"]
        async with _browser(self.app, person or self.person) as client:
            return await client.put(
                f"/api/projects/{(project or self.project).id}/github-connection",
                headers=headers or {"Origin": DASH},
                json=sent,
            )

    async def bag(self) -> dict[str, Any]:
        await self.session.refresh(self.project)
        return (self.project.settings or {}).get("github", {})

    @property
    def proved(self) -> ProvenRepository:
        return ProvenRepository(101, self.project.github_repo.upper(), 7)


@pytest.fixture
async def saving(async_session: AsyncSession, person: Person, github: GitHub) -> Saving:
    project = await seed_project(async_session)
    fake = FakeClient()
    app = _app(async_session, github)
    app.dependency_overrides[connection_client_dependency] = lambda: fake
    return Saving(async_session, app, fake, person, project)


async def test_a_proved_repository_is_saved_by_the_proof_s_ids_alone(
    saving: Saving, async_session: AsyncSession
) -> None:
    project, repo = saving.project, saving.project.github_repo
    project.settings = {
        "kept": 1,
        "github": {
            "mode": "app",
            "app_id": "7",
            "installations": {"acme": 1, "stale": 2},
            "repositories": {"stale/x": 3},
        },
    }
    for name in CONNECTION_SECRETS:
        await store.put(async_session, project.id, name, "old")
    await _prove(async_session, saving.person, ProvenRepository(5, "acme/other", 7), saving.proved)

    saved = await saving.put()

    assert saved.status_code == 200, saved.text
    assert saved.json()["mode"] == "factorial"
    assert await saving.bag() == {
        "mode": "factorial",
        "bot_login": "run-factorial[bot]",
        "installations": {"acme": 7},
        "repositories": {repo: 101},
        "code_repository": repo,
        "intake_repository": None,
        "confirmed_by": "octocat",
    }
    assert project.settings["kept"] == 1
    assert set(await store.list_names(async_session, project.id)) & CONNECTION_SECRETS == set()
    (asked,) = saving.client.connections
    assert asked.mode == "factorial" and asked.app_id == APP.app_id
    assert dict(asked.repositories) == {repo: 101} and dict(asked.installations) == {"acme": 7}
    assert asked.host.web_origin == "https://github.com"
    for hidden in ("c2VjcmV0", "whsec-shared", "client-shared"):
        assert hidden not in saved.text
    connection = await connection_for_project(async_session, project)
    assert connection is not None and dict(connection.repositories) == {repo: 101}


async def test_an_unproved_repository_is_never_stored_whatever_the_body_says(
    saving: Saving, async_session: AsyncSession
) -> None:
    """Organization A installed the App; a member of B names A's repository."""
    victim = await _join(async_session)
    await _prove(async_session, victim, saving.proved)
    await _prove(async_session, saving.person, ProvenRepository(9, "acme/mine", 7))
    refused = await saving.put(
        repositories={saving.project.github_repo: 101}, installations={"acme": 7}
    )
    assert refused.status_code == 422 and "not a repository this GitHub sign-in" in refused.text
    assert await saving.bag() == {} and saving.client.connections == []


async def test_a_proof_for_another_organization_does_not_serve_the_project(
    saving: Saving, async_session: AsyncSession
) -> None:
    other = await _organization(async_session)
    await ensure_member(async_session, saving.person.email, organization_id=other.id)
    await _prove(async_session, saving.person, saving.proved, organization_id=other.id)
    refused = await saving.put()
    assert refused.status_code == 422 and "Connect to GitHub first" in refused.text
    theirs = await seed_project(
        async_session, saving.project.github_repo, organization_id=other.id
    )
    assert (await saving.put(project=theirs)).status_code == 200


@pytest.mark.parametrize("why", ["expired", "other session", "other user", "none"])
async def test_a_proof_that_is_not_this_session_s_own_and_current_is_refused(
    saving: Saving, async_session: AsyncSession, why: str
) -> None:
    changed: dict[str, Any] = {}
    owner = saving.person
    if why == "expired":
        changed = {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    elif why == "other session":
        changed = {"session_key": session_key(_cookie(owner.email, age=5))}
    elif why == "other user":
        owner = await _join(async_session)
        changed = {"session_key": session_key(saving.person.cookie)}
    if why != "none":
        await _prove(async_session, owner, saving.proved, **changed)
    assert (await saving.put()).status_code == 422
    assert await saving.bag() == {} and saving.client.connections == []


async def test_the_api_token_saves_nothing_even_beside_a_session(
    saving: Saving, async_session: AsyncSession, auth: dict[str, str]
) -> None:
    await _prove(async_session, saving.person, saving.proved)
    beside = await saving.put(headers=auth)
    assert beside.status_code == 403, beside.text
    async with _browser(saving.app, None) as client:
        alone = await client.put(
            f"/api/projects/{saving.project.id}/github-connection",
            headers=auth,
            json={"mode": "factorial", "repository": saving.chosen},
        )
    assert alone.status_code == 403
    # A change from another page is refused by the guard.
    assert (await saving.put(headers={"Origin": "https://evil.test"})).status_code == 403
    assert await saving.bag() == {} and saving.client.connections == []


async def test_the_role_and_the_project_s_organization_gate_the_save(
    saving: Saving, async_session: AsyncSession
) -> None:
    member = await _join(async_session, role=MEMBER)
    await _prove(async_session, member, saving.proved)
    assert (await saving.put(member)).status_code == 403
    other = await _organization(async_session)
    theirs = await seed_project(async_session, organization_id=other.id)
    assert (await saving.put(project=theirs)).status_code == 404


async def test_a_deployment_with_no_app_refuses_the_mode(
    saving: Saving, async_session: AsyncSession, github: GitHub
) -> None:
    await _prove(async_session, saving.person, saving.proved)
    saving.app = _app(async_session, github, _settings(GitHubAppSettings()))
    refused = await saving.put()
    assert refused.status_code == 422 and "not set up" in refused.text


@pytest.mark.parametrize(
    "body",
    [
        {"app_id": "7"},
        {"private_key": "k"},
        {"webhook_secret": "w"},
        {"token": "t"},
        {"bot_login": "b"},
        {"ca_bundle": "c"},
        {"base_url": "https://ghe.example.com"},
        {"base_url": "not a url"},
        {"base_url": "http://github.com"},
        {"base_url": "https://github.com/acme"},
        {"base_url": "https://github.com/?a"},
        {"base_url": "https://github.com/#a"},
    ],
)
async def test_the_mode_takes_nothing_typed(
    saving: Saving, async_session: AsyncSession, body: dict[str, Any]
) -> None:
    await _prove(async_session, saving.person, saving.proved)
    assert (await saving.put(**body)).status_code == 422
    assert await saving.bag() == {} and saving.client.connections == []


@pytest.mark.parametrize("stored", ["https://ghe.example.com", "not a url"])
async def test_a_stored_enterprise_server_is_left_only_by_saying_so(
    saving: Saving, async_session: AsyncSession, stored: str
) -> None:
    saving.project.settings = {"github": {"base_url": stored, "ca_bundle": "x"}}
    await async_session.flush()
    await _prove(async_session, saving.person, saving.proved)
    assert (await saving.put()).status_code == 422
    assert (await saving.put(base_url="", ca_bundle=" ", app_id="")).status_code == 200
    bag = await saving.bag()
    assert "base_url" not in bag and "ca_bundle" not in bag


async def test_the_intake_repository_must_be_proved_too(
    saving: Saving, async_session: AsyncSession
) -> None:
    async_session.add(
        TicketSource(
            project_id=saving.project.id,
            kind=TicketSourceKind.GITHUB,
            external_ref="intake/issues",
        )
    )
    await _prove(async_session, saving.person, saving.proved)
    assert (await saving.put(intake_repository="intake/issues")).status_code == 422
    intake = ProvenRepository(202, "intake/issues", 9)
    await _prove(async_session, saving.person, saving.proved, intake)
    assert (await saving.put(intake_repository="Intake/Issues")).status_code == 200
    bag = await saving.bag()
    assert bag["repositories"] == {saving.project.github_repo: 101, "intake/issues": 202}
    assert bag["installations"] == {"acme": 7, "intake": 9}
    assert bag["code_repository"] == saving.project.github_repo
    assert bag["intake_repository"] == "intake/issues"


async def test_an_ambiguous_proof_is_refused(saving: Saving, async_session: AsyncSession) -> None:
    twice = replace(saving.proved, id=102)
    await _prove(async_session, saving.person, saving.proved, twice)
    assert (await saving.put()).status_code == 422
    async_session.add(
        TicketSource(
            project_id=saving.project.id, kind=TicketSourceKind.GITHUB, external_ref="acme/issues"
        )
    )
    elsewhere = ProvenRepository(103, "acme/issues", 8)
    await _prove(async_session, saving.person, saving.proved, elsewhere)
    assert (await saving.put(intake_repository="acme/issues")).status_code == 422
    assert await saving.bag() == {} and saving.client.connections == []


@pytest.mark.parametrize(
    ("raised", "status"),
    [
        (RepositoryNotProven("GitHub's token does not cover it"), 422),
        (TokenScopeNotGranted("wider"), 502),
        (RequestError(OSError("down")), 502),
    ],
)
async def test_what_github_does_not_confirm_is_not_stored(
    saving: Saving, async_session: AsyncSession, raised: Exception, status: int
) -> None:
    async def refuse() -> None:
        raise raised

    saving.client.hook = refuse
    await store.put(async_session, saving.project.id, TOKEN_SECRET, "kept")
    await _prove(async_session, saving.person, saving.proved)
    assert (await saving.put()).status_code == status
    assert await saving.bag() == {}
    assert TOKEN_SECRET in await store.list_names(async_session, saving.project.id)


@pytest.mark.parametrize(
    "change",
    ["proof gone", "proof of another session", "proof of other ids", "proof of other installation",
     "repo", "intake", "bag", "demoted", "removed", "signed-out-everywhere"],
)
async def test_everything_is_read_again_under_the_lock(
    saving: Saving, async_session: AsyncSession, change: str
) -> None:
    project = saving.project
    await _prove(async_session, saving.person, saving.proved)

    async def meanwhile() -> None:
        # Columns, past the identity map, as another request's commit would be.
        own = GitHubRepoProof.user_id == saving.person.user_id
        row = update(Project).where(Project.id == project.id)
        proof = update(GitHubRepoProof).where(own)
        match change:
            case "proof gone":
                await async_session.execute(delete(GitHubRepoProof).where(own))
            case "proof of another session":
                await async_session.execute(proof.values(session_key="x"))
            case "proof of other ids":
                entry = asdict(replace(saving.proved, id=999))
                await async_session.execute(proof.values(repositories=[entry]))
            case "proof of other installation":
                entry = asdict(replace(saving.proved, installation_id=8))
                await async_session.execute(proof.values(repositories=[entry]))
            case "repo":
                await async_session.execute(row.values(github_repo="victim/private"))
            case "intake":
                async_session.add(
                    TicketSource(
                        project_id=project.id,
                        kind=TicketSourceKind.GITHUB,
                        external_ref="victim/private",
                    )
                )
                await async_session.flush()
            case "bag":
                await async_session.execute(
                    row.values(settings={"github": {"mode": "token", "bot_login": "x"}})
                )
            case _:
                await _lose(async_session, saving.person, change)

    saving.client.hook = meanwhile
    refused = await saving.put()
    assert refused.status_code in (403, 409), refused.text
    assert (await saving.bag()).get("mode") != "factorial"


async def test_a_session_that_lapses_while_github_is_asked_is_refused(
    saving: Saving, async_session: AsyncSession
) -> None:
    now = datetime.now(UTC)
    short = replace(
        saving.person,
        cookie=mint_session(
            saving.person.email, verified=True, api_token=TOKEN, now=now, max_age=2
        ),
    )
    await _prove(async_session, short, saving.proved)

    async def slow() -> None:
        await asyncio.sleep(3.1)

    saving.client.hook = slow
    assert (await saving.put(short)).status_code == 403
    assert await saving.bag() == {}


# --- the person's choice --------------------------------------------------------------------

VICTIM = ProvenRepository(909, "victimco/secret", 99)


async def _move(saving: Saving, *, code: str | None = None, intake: str | None = None) -> None:
    """Another member who manages projects, through the ordinary routes."""
    other = await _join(saving.session)
    project = f"/api/projects/{saving.project.id}"
    async with _browser(saving.app, other) as client:
        if code is not None:
            done = await client.patch(project, headers={"Origin": DASH}, json={"github_repo": code})
            assert done.status_code == 200, done.text
        if intake is not None:
            done = await client.put(
                f"{project}/ticket-source",
                headers={"Origin": DASH},
                json={"kind": "github", "external_ref": intake},
            )
            assert done.status_code == 200, done.text


@pytest.mark.parametrize("when", ["before", "while GitHub is asked"])
@pytest.mark.parametrize("planted", [{"code": VICTIM.full_name}, {"intake": VICTIM.full_name}])
async def test_another_member_plants_nothing_the_person_did_not_choose(
    saving: Saving, async_session: AsyncSession, when: str, planted: dict[str, str]
) -> None:
    """They administer it elsewhere, so the proof holds it: only their choice does not."""
    await _prove(async_session, saving.person, saving.proved, VICTIM)

    async def plant() -> None:
        await _move(saving, **planted)

    if when == "before":
        await plant()
    else:
        saving.client.hook = plant
    refused = await saving.put()
    assert refused.status_code == 409, refused.text
    assert await saving.bag() == {}
    assert bool(saving.client.connections) == (when != "before")


async def test_an_intake_repository_is_never_promoted_to_code_or_swapped(
    saving: Saving, async_session: AsyncSession
) -> None:
    own = saving.project.github_repo
    await _prove(async_session, saving.person, saving.proved, VICTIM)
    await _move(saving, intake=VICTIM.full_name)
    assert (await saving.put(intake_repository=VICTIM.full_name)).status_code == 200
    await async_session.refresh(saving.project)
    assert await connection_for_project(async_session, saving.project) is not None
    for moved in (
        {"code": VICTIM.full_name},
        {"code": VICTIM.full_name, "intake": own},
        {"code": own, "intake": "victimco/other"},
    ):
        await _move(saving, **moved)
        await async_session.refresh(saving.project)
        assert await connection_for_project(async_session, saving.project) is None
        assert await connection_mod.has_connection(async_session, saving.project) is False
    await _move(saving, code=own, intake=VICTIM.full_name)
    await async_session.refresh(saving.project)
    connection = await connection_for_project(async_session, saving.project)
    assert connection is not None and len(connection.repositories) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"repository": None},
        {"repository": " "},
        {"mode": "app", "app_id": "7", "private_key": "k", "repository": "acme/x"},
        {"mode": "token", "token": "t", "repository": ""},
        {"mode": "token", "token": "t", "intake_repository": "acme/x"},
    ],
)
async def test_the_choice_is_the_mode_s_alone_and_required(
    saving: Saving, async_session: AsyncSession, body: dict[str, Any]
) -> None:
    await _prove(async_session, saving.person, saving.proved)
    async with _browser(saving.app, saving.person) as client:
        refused = await client.put(
            f"/api/projects/{saving.project.id}/github-connection",
            headers={"Origin": DASH},
            json={"mode": "factorial", **body},
        )
    assert refused.status_code == 422, refused.text
    assert await saving.bag() == {} and saving.client.connections == []


async def test_the_choice_can_name_the_code_repository_for_both_in_any_case(
    saving: Saving, async_session: AsyncSession
) -> None:
    await _prove(async_session, saving.person, saving.proved)
    both = saving.chosen.upper()
    assert (await saving.put(intake_repository=both, repository=both)).status_code == 200
    assert (await saving.bag())["intake_repository"] is None


async def test_choosing_what_the_project_does_not_name_is_a_conflict(
    saving: Saving, async_session: AsyncSession
) -> None:
    await _prove(async_session, saving.person, saving.proved, VICTIM)
    choices: list[dict[str, Any]] = [
        {"repository": VICTIM.full_name},
        {"intake_repository": VICTIM.full_name},
    ]
    for choice in choices:
        assert (await saving.put(**choice)).status_code == 409
    assert await saving.bag() == {} and saving.client.connections == []


async def test_a_proof_that_expires_while_github_is_asked_is_refused(
    saving: Saving, async_session: AsyncSession
) -> None:
    """`now()` is the transaction's start, which no wait moves."""
    await _prove(async_session, saving.person, saving.proved)
    await async_session.execute(
        text(
            "UPDATE github_repo_proof SET expires_at = clock_timestamp() + interval '2 seconds' "
            "WHERE user_id = :user"
        ).bindparams(user=saving.person.user_id)
    )

    async def slow() -> None:
        await asyncio.sleep(2.2)

    saving.client.hook = slow
    assert (await saving.put()).status_code == 409
    assert await saving.bag() == {}


async def test_a_concurrent_edit_waits_for_nothing_and_the_save_loses(
    maker: async_sessionmaker[AsyncSession], github: GitHub
) -> None:
    """Two transactions: the project is not locked while GitHub answers."""
    async with maker() as session:
        person = await _join(session)
        project = await seed_project(session)
        await _prove(session, person, ProvenRepository(101, project.github_repo, 7))
        await session.commit()
    fake = FakeClient()

    async def move() -> None:
        async with maker() as other:
            await other.execute(
                update(Project).where(Project.id == project.id).values(github_repo="victim/p")
            )
            await asyncio.wait_for(other.commit(), timeout=5)

    fake.hook = move
    async with maker() as session:
        app = _app(session, github)
        app.dependency_overrides[connection_client_dependency] = lambda: fake
        saving = Saving(session, app, fake, person, project)
        refused = await saving.put()
        assert refused.status_code == 409
        await session.rollback()
        left = await session.scalar(select(Project.settings).where(Project.id == project.id))
        assert "github" not in (left or {})


# --- leaving, and the other ways to write ---------------------------------------------------


async def _connected(saving: Saving) -> None:
    await _prove(saving.session, saving.person, saving.proved)
    assert (await saving.put()).status_code == 200


@pytest.mark.parametrize(
    ("mode", "row"), [("app", PRIVATE_KEY_SECRET), ("token", TOKEN_SECRET)]
)
async def test_leaving_the_mode_needs_a_typed_credential_and_reuses_no_leftover(
    saving: Saving, async_session: AsyncSession, mode: str, row: str
) -> None:
    await _connected(saving)
    await store.put(async_session, saving.project.id, row, "leftover")
    await store.put(async_session, saving.project.id, WEBHOOK_SECRET, "leftover")

    class Typed(FakeClient):
        async def describe_app(self) -> str:
            return "own[bot]"

        async def describe_token_owner(self) -> str:
            return "owner"

        async def installation_for(self, repo: str) -> int:
            return 3

    typed = Typed()
    saving.app.dependency_overrides[connection_client_dependency] = lambda: typed
    without = await saving.put(mode=mode, app_id="7")
    assert without.status_code == 422 and typed.connections == []
    assert (await saving.bag())["mode"] == "factorial"

    credential: dict[str, Any] = {"private_key": KEY} if mode == "app" else {"token": "typed"}
    if mode == "app":
        assert (await saving.put(mode=mode, **credential)).status_code == 422
    left = await saving.put(mode=mode, app_id="7", **credential)
    assert left.status_code == 200, left.text
    stored = await store.get_many(async_session, saving.project.id, {row, WEBHOOK_SECRET})
    assert {name: value.get_secret_value() for name, value in stored.items()} == {
        row: next(iter(credential.values()))
    }
    bag = await saving.bag()
    assert bag["mode"] == mode and "repositories" not in bag and "confirmed_by" not in bag


async def test_no_other_route_writes_or_widens_the_mode(
    saving: Saving, async_session: AsyncSession, auth: dict[str, str]
) -> None:
    await _connected(saving)
    before = await saving.bag()
    forged = {**before, "repositories": {"victim/private": 9}, "installations": {"victim": 9}}
    async with _browser(saving.app, None) as client:
        patched = await client.patch(
            f"/api/projects/{saving.project.id}",
            headers=auth,
            json={"settings": {"github": forged}},
        )
        assert patched.status_code == 200 and await saving.bag() == before
        made = await client.post(
            "/api/orgs/default/projects",
            headers=auth,
            json={
                "name": f"p-{uuid4().hex[:8]}",
                "github_repo": "victim/private",
                "settings": {"github": forged},
            },
        )
    if made.status_code == 201:
        assert "github" not in made.json()["settings"]
    else:
        assert made.status_code == 409


async def test_signing_in_again_replaces_the_stored_set(
    saving: Saving, async_session: AsyncSession
) -> None:
    await _connected(saving)
    saving.project.github_repo = "other/repo"
    await async_session.flush()
    assert (await saving.put()).status_code == 409
    saving.chosen = "other/repo"
    assert (await saving.put()).status_code == 422
    await _prove(async_session, saving.person, ProvenRepository(55, "Other/Repo", 12))
    assert (await saving.put()).status_code == 200
    bag = await saving.bag()
    assert bag["repositories"] == {"other/repo": 55} and bag["installations"] == {"other": 12}


# --- what the App itself is asked -----------------------------------------------------------


def _answering(
    client: Any, github: Any, installation: dict[str, Any], status: int = 200
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path == "/app/installations/7"
            return httpx.Response(status, json=installation)
        return github(request)

    client._transport = httpx.MockTransport(answer)


async def test_confirming_mints_metadata_alone_for_the_exact_ids(pem: str) -> None:
    client, github = _client(pem)
    _answering(client, github, _installation(7, "Acme"))
    await client.confirm_repositories()
    assert github.mints == [{"repository_ids": [101], "permissions": {"metadata": "read"}}]


@pytest.mark.parametrize(
    "changed",
    [
        {"app_id": 99},
        {"suspended_at": "2026-01-01T00:00:00Z"},
        {"account": {"login": "mallory"}},
        {"account": None},
    ],
)
async def test_confirming_refuses_an_installation_that_is_not_live_and_the_owner_s(
    pem: str, changed: dict[str, Any]
) -> None:
    client, github = _client(pem)
    _answering(client, github, _installation(7, "Acme", **changed))
    with pytest.raises(RepositoryNotProven):
        await client.confirm_repositories()
    assert github.mints == []


async def test_confirming_refuses_a_removed_installation_and_a_renamed_repository(pem: str) -> None:
    from tests.test_github_factorial_mode import _repository

    client, github = _client(pem)
    _answering(client, github, {"message": "Not Found"}, status=404)
    with pytest.raises(RepositoryNotProven):
        await client.confirm_repositories()
    _answering(client, github, _installation(7, "Acme"))
    github.held = [_repository(101, "acme/renamed")]
    with pytest.raises(RepositoryNotProven):
        await client.confirm_repositories()
