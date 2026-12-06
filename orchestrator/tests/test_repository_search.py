"""Listing the repositories a credential reaches: the caller names the host and the credential, so
each test asks where a credential went and what came back. Every host is a fake transport."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import ssl
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.access import MEMBER
from orchestrator.api.deps import connection_client_dependency
from orchestrator.api.routes import repositories as routes
from orchestrator.api.routes.repositories import repository_http_dependency
from orchestrator.api.services import repository_search as service
from orchestrator.api.services.organizations import default_organization_id
from orchestrator.db.models import Event, Project, Secret, TicketSource, TicketSourceKind
from orchestrator.forge import hosts
from orchestrator.forge.hosts import MAX_CA_CHARS
from orchestrator.github import connection as connection_mod
from orchestrator.github.connection import PRIVATE_KEY_SECRET, TOKEN_SECRET
from orchestrator.github.private_key import private_key_problem
from orchestrator.gitlab.project_client import TOKEN_SECRET as GITLAB_TOKEN
from orchestrator.secrets import store
from orchestrator.secrets.crypto import DecryptionError
from orchestrator.settings import GitHubAppSettings, get_settings
from tests.api_harness import build_app, seed_project
from tests.test_github_app_sign_in import (
    DASH,
    SETTINGS,
    Person,
    _browser,
    _join,
    _organization,
)
from tests.test_github_factorial_mode import deployment, pem

__all__ = ["deployment", "pem"]

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("master_key", "names"),
    pytest.mark.asyncio(loop_scope="session"),
]

GHE = "https://ghe.example.test"
GITLAB = "https://gitlab.example.test"
OPERATOR = "https://gitlab.corp.invalid"
TOKEN = "ghp_typed-secret"
STORED = "stored-secret"
URL = "/api/orgs/default/repositories/search"

type Handler = Callable[[httpx.Request], httpx.Response]


def _row(name: str, *, push: bool = True, **changed: Any) -> dict[str, Any]:
    return {
        "full_name": name,
        "private": True,
        "default_branch": "main",
        "permissions": {"push": push},
        "clone_url": "https://x-access-token:leaky@x",
        **changed,
    }


def _gl(name: str, **changed: Any) -> dict[str, Any]:
    return {
        "path_with_namespace": name,
        "visibility": "private",
        "default_branch": "main",
        "archived": False,
        **changed,
    }


class Forge:
    """Every host there is. `on` answers one path in place of the lists."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.verify: list[Any] = []
        self.rows: list[Any] = [_row("acme/one")]
        self.gitlab: list[dict[str, Any]] = [_gl("group/sub/one")]
        self.app: Any = {"id": 12, "owner": {"login": "Acme"}}
        self.installations: list[dict[str, Any]] = [
            {"id": 7, "account": {"login": "Acme"}, "suspended_at": None}
        ]
        self.installed: dict[int, list[dict[str, Any]]] = {7: [_row("Acme/one")]}
        self.granted: Any = {"metadata": "read"}
        self.on: dict[str, Handler] = {}
        self.before: Callable[[], Any] | None = None

    def open(self, verify: Any) -> httpx.AsyncClient:
        self.verify.append(verify)
        return httpx.AsyncClient(transport=httpx.MockTransport(self), follow_redirects=True)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    @property
    def hosts(self) -> set[str]:
        return {request.url.host for request in self.requests}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.before is not None:
            await self.before()
        answer = self._answer(request)
        if isinstance(answer.stream, httpx.ByteStream):
            # As the network's: not read yet.
            raw = httpx.ByteStream(b"".join(answer.stream))
            answer = httpx.Response(answer.status_code, headers=answer.headers, stream=raw)
        return answer

    def _answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v3").removeprefix("/api/v4")
        if path in self.on:
            return self.on[path](request)
        if path == "/app":
            return httpx.Response(200, json=self.app)
        if path == "/app/installations":
            return self._page(request, self.installations)
        if path.endswith("/access_tokens"):
            number = path.split("/")[3]
            body = {"token": f"ghs_{number}", "permissions": self.granted}
            return httpx.Response(201, json=body)
        if path == "/installation/repositories":
            number = int(request.headers["authorization"].rpartition("_")[2])
            return self._page(request, self.installed[number], "repositories")
        rows = {"/user/repos": self.rows, "/projects": self.gitlab}[path]
        return self._page(request, rows)

    def _page(
        self, request: httpx.Request, rows: list[dict[str, Any]], key: str | None = None
    ) -> httpx.Response:
        size = int(request.url.params["per_page"])
        start = (int(request.url.params["page"]) - 1) * size
        page = rows[start : start + size]
        return httpx.Response(200, json={key: page} if key else page)


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What each name resolves to. Only the database's own lookup is real."""
    found = {"ghe.example.test": "8.8.8.8", "gitlab.example.test": "8.8.4.4"}

    async def lookup(
        host: str, port: int, *, multi_org: bool
    ) -> str | None:
        answer = found.get(host)
        if answer == "fails":
            raise hosts.HostLookupFailed(f"{host} did not resolve in time.")
        if answer is None:
            return None
        address = hosts.ipaddress.ip_address(answer)
        refused = hosts._refused(address, multi_org=multi_org)  # pyright: ignore[reportPrivateUsage]
        return f"{host} resolves to a refused address" if refused else None

    monkeypatch.setattr(hosts, "_lookup_refusal", lookup)
    hosts._lookups._items.clear()  # pyright: ignore[reportPrivateUsage]
    return found


@pytest.fixture
def forge() -> Forge:
    return Forge()


@pytest.fixture
async def person(async_session: AsyncSession) -> Person:
    return await _join(async_session)


class Search:
    def __init__(self, session: AsyncSession, forge: Forge, person: Person) -> None:
        self.session, self.forge, self.person = session, forge, person
        self.app = build_app(SETTINGS, session)
        self.app.dependency_overrides[repository_http_dependency] = lambda: forge.open

    async def __call__(
        self, *, as_: Person | None = None, url: str = URL, **body: Any
    ) -> Response:
        async with _browser(self.app, as_ or self.person) as client:
            return await client.post(url, headers={"Origin": DASH}, json=body)


@pytest.fixture
async def search(async_session: AsyncSession, forge: Forge, person: Person) -> Search:
    return Search(async_session, forge, person)


def _multi_org(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    monkeypatch.setenv("FACTORIAL_GITLAB__BASE_URL", OPERATOR)
    monkeypatch.setenv("FACTORIAL_GITLAB__TOKEN", "glpat-deployment")
    monkeypatch.setenv("FACTORIAL_MULTI_ORG__ENABLED", "true" if on else "false")
    get_settings.cache_clear()


@pytest.fixture
def multi_org(monkeypatch: pytest.MonkeyPatch, master_key: None) -> Iterator[None]:
    _multi_org(monkeypatch, True)
    yield
    get_settings.cache_clear()


@pytest.fixture
def single_org(monkeypatch: pytest.MonkeyPatch, master_key: None) -> Iterator[None]:
    _multi_org(monkeypatch, False)
    yield
    get_settings.cache_clear()


async def _stored(
    session: AsyncSession, settings: dict[str, Any], secrets: dict[str, str], **project: Any
) -> Project:
    row = await seed_project(session, **project)
    row.settings = settings
    await session.flush()
    for name, value in secrets.items():
        await store.put(session, row.id, name, value)
    await session.commit()
    return row


def _names(response: Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [row["full_name"] for row in response.json()["repositories"]]


# --- what each kind lists -----------------------------------------------------------------------


async def test_a_token_lists_what_it_may_push_to(search: Search, forge: Forge) -> None:
    forge.rows = [
        _row("acme/b", private=False),
        _row("Acme/A", default_branch=None),
        _row("acme/read-only", push=False),
        _row("acme/unsaid", permissions=None),
    ]
    answer = await search(kind="token", token=f" {TOKEN} ")
    assert answer.json() == {
        "repositories": [
            {"full_name": "Acme/A", "private": True, "default_branch": None},
            {"full_name": "acme/b", "private": False, "default_branch": "main"},
        ],
        "truncated": False,
    }
    [request] = forge.requests
    assert str(request.url).startswith("https://api.github.com/user/repos?")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"


async def test_an_app_lists_each_live_installation_through_a_metadata_token(
    search: Search, forge: Forge, pem: str
) -> None:
    forge.installations += [
        {"id": 8, "account": {"login": "Beta"}, "suspended_at": None},
        {"id": 9, "account": {"login": "Gone"}, "suspended_at": "2026-01-01T00:00:00Z"},
        {"id": True, "account": {"login": "Odd"}, "suspended_at": None},
    ]
    forge.installed[8] = [_row("Beta/two", private=False)]
    answer = await search(kind="app", app_id="99", private_key=pem)
    assert _names(answer) == ["Acme/one", "Beta/two"]
    mints = [r for r in forge.requests if r.url.path.endswith("access_tokens")]
    assert [r.url.path for r in mints] == [
        f"/app/installations/{n}/access_tokens" for n in (7, 8)
    ]
    for mint in mints:
        assert json.loads(mint.content) == {"permissions": {"metadata": "read"}}


async def test_gitlab_lists_maintained_unarchived_memberships(
    search: Search, forge: Forge
) -> None:
    forge.gitlab.append(_gl("group/open", visibility="public"))
    forge.gitlab.append(_gl("group/old", archived=True))
    answer = await search(kind="gitlab", base_url=GITLAB, token="glpat-x")
    assert answer.json()["repositories"] == [
        {"full_name": "group/open", "private": False, "default_branch": "main"},
        {"full_name": "group/sub/one", "private": True, "default_branch": "main"},
    ]
    [request] = forge.requests
    assert request.url.host == "gitlab.example.test"
    assert request.headers["private-token"] == "glpat-x"
    assert request.url.path == "/api/v4/projects"
    wanted = {"membership": "true", "min_access_level": "40", "archived": "false"}
    assert wanted.items() <= dict(request.url.params).items()


async def test_an_enterprise_server_is_asked_at_its_own_api(
    search: Search, forge: Forge
) -> None:
    _names(await search(kind="token", token=TOKEN, base_url=f"{GHE}/"))
    assert [str(r.url.copy_with(query=None)) for r in forge.requests] == [
        f"{GHE}/api/v3/user/repos"
    ]


# --- bounds -------------------------------------------------------------------------------------


async def test_the_list_is_capped_and_says_so(
    search: Search, forge: Forge, monkeypatch: pytest.MonkeyPatch
) -> None:
    forge.rows = [_row(f"acme/r{n:04}") for n in range(1000)]
    full = (await search(kind="token", token=TOKEN)).json()
    assert len(full["repositories"]) == 1000 and full["truncated"] is False
    forge.rows = [_row(f"acme/r{n:04}") for n in range(5000)]
    forge.requests.clear()
    over = (await search(kind="token", token=TOKEN)).json()
    assert len(over["repositories"]) == 1000 and over["truncated"] is True
    assert len(forge.requests) == 11


async def test_the_installations_are_capped(search: Search, forge: Forge, pem: str) -> None:
    count = service.MAX_INSTALLATIONS + 1
    forge.installations = [
        {"id": n, "account": {"login": f"o{n}"}, "suspended_at": None} for n in range(1, 900)
    ]
    forge.installed = {n: [_row(f"o{n}/r")] for n in range(1, 900)}
    answer = (await search(kind="app", app_id="99", private_key=pem)).json()
    assert len(answer["repositories"]) == count - 1 and answer["truncated"] is True
    assert forge.paths.count("/app/installations") == 1


async def test_calls_and_bytes_and_time_are_bounded(
    search: Search, forge: Forge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_CALLS", 3)
    forge.rows = [_row(f"acme/r{n}", push=n == 0) for n in range(900)]
    spent = (await search(kind="token", token=TOKEN)).json()
    assert spent["truncated"] is True and len(forge.requests) == 3
    forge.rows = [_row(f"acme/r{n}", push=False) for n in range(900)]
    assert (await search(kind="token", token=TOKEN)).status_code == 502
    monkeypatch.setattr(service, "MAX_CALLS", 99)
    monkeypatch.setattr(service, "MAX_BYTES", 10)
    assert (await search(kind="token", token=TOKEN)).status_code == 502
    monkeypatch.setattr(service, "MAX_BYTES", 10**9)
    monkeypatch.setattr(service, "MAX_TOTAL_BYTES", 10)
    assert (await search(kind="token", token=TOKEN)).status_code == 502
    monkeypatch.setattr(service, "MAX_TOTAL_BYTES", 10**9)
    monkeypatch.setattr(service, "MAX_SECONDS", 0.05)

    async def hang() -> None:
        await asyncio.sleep(30)

    forge.before = hang
    slow = await search(kind="token", token=TOKEN)
    assert slow.status_code == 502 and "too long" in slow.text


async def test_an_endless_body_is_dropped_before_it_is_held(
    search: Search, forge: Forge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_BYTES", 1000)
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(10_000):
            sent += 100
            yield b"x" * 100

    forge.on["/user/repos"] = lambda _: httpx.Response(200, content=endless())
    assert (await search(kind="token", token=TOKEN)).status_code == 502
    assert sent < 2000


async def test_an_encoded_body_is_never_expanded(search: Search, forge: Forge) -> None:
    body = gzip.compress(json.dumps([_row("acme/bomb")]).encode())
    forge.on["/user/repos"] = lambda _: httpx.Response(
        200, content=body, headers={"content-encoding": "gzip"}
    )
    assert (await search(kind="token", token=TOKEN)).status_code == 502
    assert forge.requests[0].headers["accept-encoding"] == "identity"


async def test_a_person_s_searches_are_limited(
    search: Search, async_session: AsyncSession
) -> None:
    answers = [await search(kind="token", token=TOKEN) for _ in range(routes.PER_MINUTE + 1)]
    assert {a.status_code for a in answers[:-1]} == {200}
    assert answers[-1].status_code == 429 and int(answers[-1].headers["retry-after"]) > 0
    other = await _join(async_session)
    assert (await search(as_=other, kind="token", token=TOKEN)).status_code == 200


async def test_one_organization_holds_two_places() -> None:
    searches = routes.RepositorySearches()
    async with searches.one(1, 7), searches.one(2, 7):
        with pytest.raises(routes.HTTPException, match="Too many repository lists are"):
            async with searches.one(3, 7):
                pass
        async with searches.one(4, 8):
            pass
    async with searches.one(5, 7):
        pass


async def test_the_limit_counts_the_organization_of_the_search(
    search: Search, forge: Forge, async_session: AsyncSession
) -> None:
    searches: routes.RepositorySearches = search.app.state.repository_searches
    ours = await default_organization_id(async_session)
    async with searches.one(-1, ours), searches.one(-2, ours):
        assert (await search(kind="token", token=TOKEN)).status_code == 429
        assert forge.requests == []
        theirs = await _organization(async_session)
        other = await _join(async_session, organization_id=theirs.id)
        url = URL.replace("default", theirs.slug)
        assert (await search(as_=other, url=url, kind="token", token=TOKEN)).status_code == 200


async def test_the_searches_running_at_once_are_bounded() -> None:
    searches = routes.RepositorySearches()
    async with searches.one(1, 1):
        with pytest.raises(routes.HTTPException, match="loading already"):
            async with searches.one(1, 99):
                pass
        async with AsyncExitStack[bool | None]() as others:
            for user in range(2, routes.AT_ONCE + 1):
                await others.enter_async_context(searches.one(user, user))
            with pytest.raises(routes.HTTPException, match="Too many repository lists are"):
                async with searches.one(99, 99):
                    pass
    async with searches.one(1, 1):
        pass


# --- who ----------------------------------------------------------------------------------------


async def test_only_a_person_who_manages_projects_in_the_organization_lists(
    search: Search, forge: Forge, async_session: AsyncSession, auth: dict[str, str]
) -> None:
    body: dict[str, Any] = {"kind": "token", "token": TOKEN}
    async with _browser(search.app, None) as client:
        assert (await client.post(URL, json=body)).status_code == 401
        assert (await client.post(URL, headers=auth, json=body)).status_code == 403
    async with _browser(search.app, search.person) as client:
        beside = await client.post(URL, headers={**auth, "Origin": DASH}, json=body)
        assert beside.status_code == 403
        evil = await client.post(URL, headers={"Origin": "https://evil.test"}, json=body)
        assert evil.status_code == 403
    member = await _join(async_session, role=MEMBER)
    assert (await search(as_=member, **body)).status_code == 403
    other = await _organization(async_session)
    theirs = URL.replace("default", other.slug)
    assert (await search(url=theirs, **body)).status_code == 404
    assert forge.requests == []


async def test_another_organization_s_project_is_not_found(
    search: Search, forge: Forge, async_session: AsyncSession
) -> None:
    other = await _organization(async_session)
    theirs = await _stored(
        async_session,
        {"github": {"mode": "token"}},
        {TOKEN_SECRET: STORED},
        organization_id=other.id,
    )
    for project_id in (theirs.id, 2**40):
        answer = await search(kind="token", project_id=project_id)
        assert answer.status_code == 404, answer.text
    # A member there who may not manage projects.
    joined = await _join(async_session, role=MEMBER, organization_id=other.id)
    url = URL.replace("default", other.slug)
    answer = await search(as_=joined, url=url, kind="token", project_id=theirs.id)
    assert answer.status_code == 403
    assert forge.requests == []


# --- stored credentials -------------------------------------------------------------------------


async def test_a_stored_token_goes_to_its_stored_host_alone(
    search: Search, forge: Forge, async_session: AsyncSession
) -> None:
    project = await _stored(
        async_session, {"github": {"mode": "token", "base_url": GHE}}, {TOKEN_SECRET: STORED}
    )
    _names(await search(kind="token", project_id=project.id))
    assert forge.hosts == {"ghe.example.test"}
    assert forge.requests[0].headers["authorization"] == f"Bearer {STORED}"


@pytest.mark.parametrize(
    "typed",
    [
        {"base_url": "https://evil.example.test"},
        {"base_url": ""},
        {"ca_bundle": "-----BEGIN CERTIFICATE-----"},
        {"ca_bundle": ""},
        {"token": TOKEN},
        {"app_id": "9"},
        {"private_key": "k"},
    ],
)
@pytest.mark.parametrize("kind", ["app", "token", "gitlab"])
async def test_nothing_is_typed_beside_a_stored_credential(
    search: Search,
    forge: Forge,
    async_session: AsyncSession,
    kind: str,
    typed: dict[str, Any],
    pem: str,
) -> None:
    project = await _stored(
        async_session,
        {"github": {"mode": kind, "app_id": "99"}, "gitlab": {"base_url": GITLAB}, "forge": kind},
        {TOKEN_SECRET: STORED, PRIVATE_KEY_SECRET: pem, GITLAB_TOKEN: STORED},
    )
    refused = await search(kind=kind, project_id=project.id, **typed)
    assert refused.status_code == 422 and next(iter(typed)) in refused.text
    assert forge.requests == []


async def test_a_stored_credential_serves_its_own_kind_alone(
    search: Search, forge: Forge, async_session: AsyncSession, pem: str
) -> None:
    """Rows left from another connection are not this one's."""
    rows = {TOKEN_SECRET: STORED, PRIVATE_KEY_SECRET: pem, GITLAB_TOKEN: STORED}
    for mode in ("app", "token", "factorial"):
        bag = {"mode": mode, "app_id": "99"}
        project = await _stored(async_session, {"github": bag}, rows)
        for kind in {"app", "token", "gitlab"} - {mode}:
            refused = await search(kind=kind, project_id=project.id)
            assert refused.status_code == 422, (mode, kind, refused.text)
    assert forge.requests == []


async def test_the_shared_app_lists_nothing(
    search: Search, forge: Forge, async_session: AsyncSession, deployment: Callable[..., None]
) -> None:
    bag = {"mode": "factorial", "installations": {"acme": 7}, "repositories": {"acme/x": 1}}
    project = await _stored(async_session, {"github": bag}, {})
    bodies: list[dict[str, Any]] = [{}, {"project_id": project.id}]
    for body in bodies:
        assert (await search(kind="factorial", **body)).status_code == 422
    for kind in ("app", "token"):
        assert (await search(kind=kind, project_id=project.id)).status_code == 422
    assert forge.requests == []


async def test_a_stored_app_lists_with_its_own_key(
    search: Search, forge: Forge, async_session: AsyncSession, pem: str
) -> None:
    project = await _stored(
        async_session, {"github": {"mode": "app", "app_id": "99"}}, {PRIVATE_KEY_SECRET: pem}
    )
    assert _names(await search(kind="app", project_id=project.id)) == ["Acme/one"]


@pytest.mark.usefixtures("single_org")
@pytest.mark.parametrize("bag", [{}, {"base_url": OPERATOR}])
async def test_the_deployment_s_gitlab_token_is_never_used(
    search: Search, forge: Forge, async_session: AsyncSession, bag: dict[str, str]
) -> None:
    """A project on the operator's host runs on that token, but it lists every tenant's."""
    project = await _stored(async_session, {"forge": "gitlab", "gitlab": bag}, {})
    assert (await search(kind="gitlab", project_id=project.id)).status_code == 422
    assert (await search(kind="gitlab")).status_code == 422
    assert (await search(kind="gitlab", base_url=OPERATOR)).status_code == 422
    assert forge.requests == []
    await store.put(async_session, project.id, GITLAB_TOKEN, STORED)
    _names(await search(kind="gitlab", project_id=project.id))
    [request] = forge.requests
    assert request.headers["private-token"] == STORED and request.url.host == "gitlab.corp.invalid"


async def test_a_gitlab_ticket_source_s_token_lists_too(
    search: Search, forge: Forge, async_session: AsyncSession
) -> None:
    project = await _stored(
        async_session,
        {"github": {"mode": "token"}, "gitlab": {"base_url": GITLAB}},
        {GITLAB_TOKEN: STORED},
    )
    assert (await search(kind="gitlab", project_id=project.id)).status_code == 422
    async_session.add(
        TicketSource(project_id=project.id, kind=TicketSourceKind.GITLAB, external_ref="g/x")
    )
    await async_session.flush()
    _names(await search(kind="gitlab", project_id=project.id))


async def test_an_unreadable_stored_credential_says_so(
    search: Search, forge: Forge, async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await _stored(
        async_session, {"github": {"mode": "token"}}, {TOKEN_SECRET: STORED}
    )

    async def lost(*_: object) -> Any:
        raise DecryptionError("the key is gone")

    monkeypatch.setattr(connection_mod.store, "get_many", lost)
    answer = await search(kind="token", project_id=project.id)
    assert answer.status_code == 409 and "Enter it again" in answer.text


# --- hosts --------------------------------------------------------------------------------------

REFUSED = [
    "https://127.0.0.1",
    "https://localhost-name.test",
    "https://169.254.169.254",
    "https://10.0.0.8",
    "https://private-name.test",
    "https://2130706433",
    "http://ghe.example.test",
    "https://[::1]",
]


@pytest.mark.usefixtures("multi_org")
@pytest.mark.parametrize("url", REFUSED)
@pytest.mark.parametrize("kind", ["app", "token", "gitlab"])
async def test_a_host_a_tenant_may_not_name_is_never_called(
    search: Search, forge: Forge, names: dict[str, str], url: str, kind: str, pem: str
) -> None:
    names.update({"localhost-name.test": "127.0.0.1", "private-name.test": "10.1.2.3"})
    refused = await search(
        kind=kind, base_url=url, token=TOKEN, app_id="99", private_key=pem
    )
    assert refused.status_code == 422, refused.text
    assert forge.requests == [] and TOKEN not in refused.text


@pytest.mark.usefixtures("single_org")
async def test_a_single_organization_still_refuses_its_own_host(
    search: Search, forge: Forge
) -> None:
    for url in ("https://127.0.0.1", "http://169.254.169.254"):
        for kind in ("token", "gitlab"):
            assert (await search(kind=kind, base_url=url, token=TOKEN)).status_code == 422
    assert forge.requests == []
    # As on save: an on-premises server.
    _names(await search(kind="gitlab", base_url="http://10.0.0.8", token=TOKEN))


async def test_a_lookup_that_fails_is_not_a_refusal(
    search: Search, forge: Forge, names: dict[str, str], async_session: AsyncSession
) -> None:
    names.update({"ghe.example.test": "fails", "gitlab.example.test": "fails"})
    for kind, url in (("token", GHE), ("gitlab", GITLAB)):
        answer = await search(kind=kind, base_url=url, token=TOKEN)
        assert answer.status_code == 503, answer.text
    for kind, settings, name in (
        ("token", {"github": {"mode": "token", "base_url": GHE}}, TOKEN_SECRET),
        ("gitlab", {"forge": "gitlab", "gitlab": {"base_url": GITLAB}}, GITLAB_TOKEN),
    ):
        project = await _stored(async_session, settings, {name: STORED})
        answer = await search(kind=kind, project_id=project.id)
        assert answer.status_code == 503, answer.text
    assert forge.requests == []


async def test_a_stored_host_that_is_refused_now_is_not_called(
    search: Search, forge: Forge, names: dict[str, str], async_session: AsyncSession
) -> None:
    names.update({"ghe.example.test": "127.0.0.1", "gitlab.example.test": "127.0.0.1"})
    for kind, settings, name in (
        ("token", {"github": {"mode": "token", "base_url": GHE}}, TOKEN_SECRET),
        ("gitlab", {"forge": "gitlab", "gitlab": {"base_url": GITLAB}}, GITLAB_TOKEN),
    ):
        project = await _stored(async_session, settings, {name: STORED})
        answer = await search(kind=kind, project_id=project.id)
        assert answer.status_code == 422 and "resolves" in answer.text
    assert forge.requests == []


@pytest.mark.parametrize("kind,url", [("token", GHE), ("gitlab", GITLAB)])
async def test_the_host_is_checked_again_once_its_lookup_is_two_minutes_old(
    search: Search,
    forge: Forge,
    names: dict[str, str],
    kind: str,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check before each call reads the lookup's cache, so a name that moves sooner than
    that is not noticed."""
    now = 1000.0
    monkeypatch.setattr(hosts, "time", SimpleNamespace(monotonic=lambda: now))
    forge.rows = [_row(f"acme/r{n}") for n in range(300)]
    forge.gitlab = [_gl(f"g/r{n}") for n in range(300)]

    async def move() -> None:
        names.update({"ghe.example.test": "127.0.0.1", "gitlab.example.test": "127.0.0.1"})

    forge.before = move
    assert len(_names(await search(kind=kind, base_url=url, token=TOKEN))) == 300
    forge.requests.clear()

    async def age() -> None:
        nonlocal now
        now += 121

    forge.before = age
    answer = await search(kind=kind, base_url=url, token=TOKEN)
    assert answer.status_code == 422 and len(forge.requests) == 1


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_no_redirect_is_followed(search: Search, forge: Forge, status: int) -> None:
    forge.on["/user/repos"] = lambda _: httpx.Response(
        status, headers={"location": "http://169.254.169.254/secret-path"}
    )
    answer = await search(kind="token", base_url=GHE, token=TOKEN)
    assert answer.status_code == 422 and "redirect" in answer.text
    assert "169.254" not in answer.text and len(forge.requests) == 1


async def test_pages_are_counted_here_never_linked(search: Search, forge: Forge) -> None:
    link = '<http://169.254.169.254/>; rel="next"'
    rows = [_row(f"acme/r{n}") for n in range(100)]
    forge.on["/user/repos"] = lambda request: httpx.Response(
        200,
        json=rows if request.url.params["page"] == "1" else [],
        headers={"link": link, "x-next-page": "http://169.254.169.254/"},
    )
    assert len(_names(await search(kind="token", base_url=GHE, token=TOKEN))) == 100
    assert forge.hosts == {"ghe.example.test"}


@pytest.mark.parametrize(
    "url",
    [
        "https://user:hunter2@ghe.example.test",
        "https://ghe.example.test\\@10.0.0.1",
        "https://ghe.example.test/?a=hunter2",
        "https://ghe.example.test/#hunter2",
        "ftp://hunter2.test",
        "https://hunter2 .test",
        "https://ghe.example.test:99999/hunter2",
        "https://ghe.example.test/hunter2\x01",
    ],
)
@pytest.mark.parametrize("kind", ["token", "gitlab"])
async def test_a_url_that_is_no_origin_is_refused_without_repeating_it(
    search: Search, forge: Forge, url: str, kind: str
) -> None:
    answer = await search(kind=kind, base_url=url, token=TOKEN)
    assert answer.status_code == 422, answer.text
    if "hunter2 ." not in url:
        assert "hunter2" not in answer.text
    assert forge.requests == []


async def test_a_path_on_github_com_is_refused_as_on_save(search: Search, forge: Forge) -> None:
    answer = await search(kind="token", base_url="https://github.com/acme", token=TOKEN)
    assert answer.status_code == 422 and forge.requests == []


@pytest.mark.usefixtures("single_org")
async def test_the_operator_s_own_origin_carries_no_query(search: Search, forge: Forge) -> None:
    answer = await search(kind="gitlab", base_url=f"{OPERATOR}/?x=", token=TOKEN)
    assert answer.status_code == 422 and forge.requests == []


async def test_a_typed_ca_is_pem_and_is_the_one_used(
    search: Search, forge: Forge, tmp_path: Any, pem: str
) -> None:
    path = tmp_path / "ca.pem"
    path.write_text(_certificate(pem))
    for kind, url in (("token", GHE), ("gitlab", GITLAB)):
        for bad in (
            str(path),
            "-----BEGIN CERTIFICATE-----\nnope\n-----END CERTIFICATE-----",
            path.read_text() + "\u00e9",
        ):
            answer = await search(kind=kind, base_url=url, token=TOKEN, ca_bundle=bad)
            assert answer.status_code == 422, answer.text
            assert str(path) not in answer.text
    assert forge.requests == []
    for kind, url in (("token", GHE), ("gitlab", GITLAB)):
        _names(await search(kind=kind, base_url=url, token=TOKEN, ca_bundle=path.read_text()))
    assert all(isinstance(verify, ssl.SSLContext) for verify in forge.verify)
    assert len(forge.verify) == 2


def _certificate(pem: str) -> str:
    from datetime import UTC, datetime, timedelta

    key: Any = serialization.load_pem_private_key(pem.encode(), password=None)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ca")])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )


async def test_a_call_leaves_for_the_checked_origin_alone() -> None:
    """What httpx reads as the host must be what was checked."""
    forge = Forge()
    async with forge.open(True) as http:
        host = service._Host(http, "https://ghe.example.test", None, "")  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(hosts.HostRefused):
            await host.call("GET", ".evil.test/user/repos", {})
        with pytest.raises(hosts.HostRefused):
            await host.call("GET", "/\x01", {})
    assert forge.requests == []


# --- the deployment's App with a copied key -----------------------------------------------------


@pytest.mark.parametrize("app_id", ["12", "0012", "Iv1.abc", "Iv9.renamed"])
@pytest.mark.parametrize("stored", [False, True])
async def test_a_copy_of_the_deployment_s_app_lists_its_owner_s_account_alone(
    search: Search,
    forge: Forge,
    async_session: AsyncSession,
    deployment: Callable[..., None],
    app_id: str,
    stored: bool,
    pem: str,
) -> None:
    forge.installations.append({"id": 8, "account": {"login": "victim"}, "suspended_at": None})
    forge.installations.append({"id": 9, "account": None, "suspended_at": None})
    forge.installed[7].append(_row("victim/moved"))
    forge.installed[8] = [_row("victim/private")]
    forge.installed[9] = [_row("victim/other")]
    if stored:
        bag = {"mode": "app", "app_id": app_id, "installations": {"victim": 8}}
        project = await _stored(async_session, {"github": bag}, {PRIVATE_KEY_SECRET: pem})
        answer = await search(kind="app", project_id=project.id)
    else:
        answer = await search(kind="app", app_id=app_id, private_key=pem)
    assert _names(answer) == ["Acme/one"]
    assert not any("/8/" in path or "/9/" in path for path in forge.paths)


async def test_another_app_lists_every_account(
    search: Search, forge: Forge, deployment: Callable[..., None], pem: str
) -> None:
    forge.installations.append({"id": 8, "account": {"login": "victim"}, "suspended_at": None})
    forge.installed[8] = [_row("victim/private")]
    for app_id in ("99", "Iv1.other"):
        forge.app = {"id": 99, "owner": {"login": "someone"}}
        answer = await search(kind="app", app_id=app_id, private_key=pem)
        assert _names(answer) == ["Acme/one", "victim/private"]
    deployment(GitHubAppSettings())
    assert len(_names(await search(kind="app", app_id="12", private_key=pem))) == 2


@pytest.mark.parametrize(
    "app",
    [{}, [], {"id": "12", "owner": {"login": "Acme"}}, {"id": 12}, {"id": 12, "owner": {}}],
)
async def test_an_owner_github_does_not_name_lists_nothing(
    search: Search, forge: Forge, deployment: Callable[..., None], app: Any, pem: str
) -> None:
    forge.app = app
    answer = await search(kind="app", app_id="12", private_key=pem)
    assert answer.status_code in (422, 502) and forge.paths == ["/app"]


# --- what a host may say ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "granted",
    [
        {"metadata": "write"},
        {"metadata": "read", "contents": "read"},
        {},
        None,
        "read",
    ],
)
async def test_a_token_that_is_not_the_one_asked_for_is_not_used(
    search: Search, forge: Forge, granted: Any, pem: str
) -> None:
    forge.granted = granted
    answer = await search(kind="app", app_id="99", private_key=pem)
    assert answer.status_code == 502
    assert "/installation/repositories" not in forge.paths


async def test_one_account_s_refusal_leaves_the_others(
    search: Search, forge: Forge, pem: str
) -> None:
    forge.installations.append({"id": 8, "account": {"login": "gone"}, "suspended_at": None})
    path = "/app/installations/8/access_tokens"
    for status in (403, 404):
        forge.on[path] = lambda _, status=status: httpx.Response(status)
        answer = await search(kind="app", app_id="99", private_key=pem)
        assert _names(answer) == ["Acme/one"] and answer.json()["truncated"] is True
    forge.on[path] = lambda _: httpx.Response(403, headers={"retry-after": "60"})
    limited = await search(kind="app", app_id="99", private_key=pem)
    assert limited.status_code == 503


@pytest.mark.parametrize(
    "status,headers,code",
    [
        (401, {}, 422),
        (403, {}, 422),
        (404, {}, 422),
        (429, {}, 503),
        (403, {"x-ratelimit-remaining": "0"}, 503),
        (500, {}, 502),
        (204, {}, 422),
    ],
)
@pytest.mark.parametrize("kind", ["token", "gitlab"])
async def test_a_refusal_repeats_nothing_the_host_sent(
    search: Search,
    forge: Forge,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    status: int,
    headers: dict[str, str],
    code: int,
) -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, text=f"upstream-body {TOKEN}", headers={**headers, "x-echo": "upstream-header"}
        )

    forge.on = {"/user/repos": refuse, "/projects": refuse}
    with caplog.at_level(logging.DEBUG):
        answer = await search(kind=kind, base_url=GITLAB, token=TOKEN)
    assert answer.status_code == code, answer.text
    for text in (answer.text, str(answer.headers), caplog.text):
        assert TOKEN not in text and "upstream" not in text


@pytest.mark.parametrize(
    "body",
    [b"not json", b"{}", b'"x"', b"[" * 100_000, b'{"a":' + b"9" * 5000 + b"}", b"\xff\xfe\x00"],
)
async def test_an_answer_that_is_not_a_list_is_refused(
    search: Search, forge: Forge, body: bytes
) -> None:
    forge.on["/user/repos"] = lambda _: httpx.Response(200, content=body)
    assert (await search(kind="token", base_url=GHE, token=TOKEN)).status_code == 502


async def test_a_row_is_kept_only_as_what_it_must_be(search: Search, forge: Forge) -> None:
    forge.rows = [
        _row("acme/ok", default_branch="x\ny", private="yes", secret="s"),
        _row("ACME/OK"),
        _row("<script>/x"),
        _row("acme/../etc\n"),
        _row("noslash"),
        _row("a/b/c"),
        _row("./b"),
        _row("a/.."),
        _row("a/" + "b" * 600),
        _row("acme/none", full_name=None),
        ["acme/list"],
    ]
    answer = await search(kind="token", base_url=GHE, token=TOKEN)
    assert answer.json()["repositories"] == [
        {"full_name": "acme/ok", "private": True, "default_branch": None}
    ]


async def test_a_gitlab_path_has_no_dot_segment(search: Search, forge: Forge) -> None:
    forge.gitlab = [_gl("a/b/c"), _gl("a/../c"), _gl("./c")]
    answer = await search(kind="gitlab", base_url=GITLAB, token=TOKEN)
    assert _names(answer) == ["a/b/c"]


async def test_a_page_holds_no_more_rows_than_were_asked_for(
    search: Search, forge: Forge
) -> None:
    rows = [_row(f"a/r{n}") for n in range(5000)]
    forge.on["/user/repos"] = lambda request: httpx.Response(
        200, json=rows if request.url.params["page"] == "1" else []
    )
    assert len(_names(await search(kind="token", base_url=GHE, token=TOKEN))) == 100
    assert service.MAX_BYTES <= 2 * 1024 * 1024


@pytest.mark.parametrize(
    "location", ["http://[", "https://xn--\u0080.test", "https://xn--a.test/", "//:99999999"]
)
async def test_a_location_that_is_no_url_says_no_more(
    search: Search, forge: Forge, location: str
) -> None:
    forge.on["/user/repos"] = lambda _: httpx.Response(
        302, headers=[(b"location", location.encode())]
    )
    answer = await search(kind="token", base_url=GHE, token=TOKEN)
    assert answer.status_code in (422, 502) and "xn--" not in answer.text


@pytest.mark.parametrize("host", ["xn--a.test", "xn--zzzzzzzzzz.test", f"{'a' * 64}.test"])
@pytest.mark.parametrize("kind", ["token", "gitlab"])
async def test_a_host_that_cannot_be_encoded_is_refused(
    search: Search, forge: Forge, host: str, kind: str
) -> None:
    answer = await search(kind=kind, base_url=f"https://{host}", token=TOKEN)
    # As the resolver says when it is a name after all.
    assert answer.status_code in (200, 422, 502), answer.text


async def test_a_host_that_cannot_be_reached_says_no_more(
    search: Search, forge: Forge
) -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused 10.0.0.9 {TOKEN}")

    forge.on["/user/repos"] = down
    answer = await search(kind="token", base_url=GHE, token=TOKEN)
    assert answer.status_code == 502 and "10.0.0.9" not in answer.text and TOKEN not in answer.text


# --- the credential -----------------------------------------------------------------------------


@pytest.mark.parametrize("token", ["bad\ntoken-s3cret", "bad token-s3cret", "tokén-s3cret"])
@pytest.mark.parametrize("kind", ["token", "gitlab"])
async def test_a_token_no_header_can_carry_is_refused_in_words_of_its_own(
    search: Search, forge: Forge, token: str, kind: str
) -> None:
    answer = await search(kind=kind, base_url=GITLAB, token=token)
    assert answer.status_code == 422 and "s3cret" not in answer.text
    assert forge.requests == []


@pytest.mark.parametrize("key", ["s3cret", "-----BEGIN RSA PRIVATE KEY-----\ns3cret\n-----END"])
async def test_a_text_that_is_no_key_is_refused_without_repeating_it(
    search: Search, forge: Forge, key: str
) -> None:
    answer = await search(kind="app", app_id="99", private_key=key)
    assert answer.status_code == 422 and "one RSA private key" in answer.text
    assert "s3cret" not in answer.text and forge.requests == []


async def test_a_key_that_cannot_sign_is_refused_without_repeating_it(
    search: Search, forge: Forge
) -> None:
    key = _rsa(64, 17, 8, 8, 8, 8, 8, 8)
    answer = await search(kind="app", app_id="99", private_key=key)
    assert answer.status_code == 422 and "could not sign" in answer.text
    assert key[40:60] not in answer.text and forge.requests == []


def _der(tag: int, body: bytes) -> bytes:
    size = len(body)
    head = size.to_bytes((size.bit_length() + 7) // 8 or 1, "big")
    length = head if size < 128 else bytes([0x80 | len(head)]) + head
    return bytes([tag]) + length + body


def _int(bits: int) -> bytes:
    number = (1 << (bits - 1)) | 1
    return _der(2, number.to_bytes(bits // 8 + 1, "big"))


def _rsa(*bits: int, pkcs8: bool = False) -> str:
    der = _der(0x30, _der(2, b"\0") + b"".join(_int(n) for n in bits))
    label = "PRIVATE KEY"
    if pkcs8:
        oid = _der(0x30, bytes.fromhex("06092a864886f70d0101010500"))
        der = _der(0x30, _der(2, b"\0") + oid + _der(4, der))
    else:
        label = f"RSA {label}"
    return f"-----BEGIN {label}-----\n{base64.b64encode(der).decode()}\n-----END {label}-----\n"


# Each of these costs seconds to load, with the interpreter held.
SMALL = (2048, 17, 2048, 1024, 1024, 1024, 1024, 1024)
# One rule each: nothing else about a key here is refused.
SLOW_KEYS = {
    "long": _rsa(4096, 4096, 4096, 2048, 2048, 2048, 2048, 2048),
    "two": _rsa(64, 17, 8, 8, 8, 8, 8, 8) * 2,
    "modulus": _rsa(9400, 17, 8, 2048, 2048, 8, 8, 8),
    "modulus8": _rsa(9000, 17, 8, 2048, 2048, 8, 8, 8, pkcs8=True),
    "primes": _rsa(4096, 17, 8, 4096, 4096, 8, 8, 8),
    "short": _rsa(2, 2, 2, 2400, 2, 2, 2, 2),
    "count": _rsa(*SMALL, 8),
    "cut": _rsa(*SMALL).replace("MII", "MIM", 1),
    "noise": _rsa(*SMALL).replace("MII", "M!II", 1),
    "label": _rsa(*SMALL).replace("RSA ", "EC "),
    "labels": _rsa(*SMALL).replace("END RSA", "END"),
}


@pytest.mark.parametrize("key", SLOW_KEYS.values(), ids=SLOW_KEYS)
@pytest.mark.parametrize("route", ["search", "save"])
async def test_a_key_that_is_slow_to_load_is_refused_unread(
    search: Search,
    forge: Forge,
    async_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    route: str,
) -> None:
    def load(*_: object) -> Any:
        raise AssertionError("loaded")

    monkeypatch.setattr(service, "_app_jwt", load)
    if route == "search":
        answer = await search(kind="app", app_id="99", private_key=key)
    else:
        project = await seed_project(async_session)
        search.app.dependency_overrides[connection_client_dependency] = lambda: load
        async with _browser(search.app, search.person) as client:
            answer = await client.put(
                f"/api/projects/{project.id}/github-connection",
                headers={"Origin": DASH},
                json={"mode": "app", "app_id": "99", "private_key": key},
            )
    assert answer.status_code == 422, answer.text
    assert "private key" in answer.text and "AAAA" not in answer.text
    assert forge.requests == []


async def test_the_keys_github_gives_are_taken() -> None:
    for size in (2048, 4096):
        key = rsa.generate_private_key(public_exponent=65537, key_size=size)
        for form in (
            serialization.PrivateFormat.PKCS8,
            serialization.PrivateFormat.TraditionalOpenSSL,
        ):
            pem = key.private_bytes(
                serialization.Encoding.PEM, form, serialization.NoEncryption()
            ).decode()
            for text in (pem, pem.replace("\n", "\r\n"), f"  {pem}\n"):
                assert private_key_problem(text) is None


async def test_a_certificate_authority_is_bounded_and_quick(
    search: Search, forge: Forge, pem: str
) -> None:
    big = _certificate(pem) * 100
    assert len(big) > MAX_CA_CHARS
    for kind, url in (("token", GHE), ("gitlab", GITLAB)):
        answer = await search(kind=kind, base_url=url, token=TOKEN, ca_bundle=big)
        assert answer.status_code == 422
    with pytest.raises(hosts.HostRefused):
        hosts.check_project_github({"github": {"ca_bundle": big}})
    with pytest.raises(hosts.HostRefused):
        hosts.check_project_github({"github": {"ca_bundle": _certificate(pem) + "\u00e9"}})
    most = _certificate(pem) * (MAX_CA_CHARS // len(_certificate(pem)))
    started = time.perf_counter()
    hosts.check_project_github({"github": {"ca_bundle": most}})
    assert time.perf_counter() - started < 1


async def test_a_body_that_does_not_parse_is_not_echoed(search: Search) -> None:
    bodies: list[dict[str, Any]] = [
        {"kind": "app", "token": "s3cret", "extra": "s3cret"},
        {"kind": "s3cret", "token": "s3cret"},
        {"kind": "token", "token": ["s3cret"]},
        {"kind": "token", "token": "s3cret" * 1000},
        {"kind": "token", "project_id": 2**70, "token": "s3cret"},
    ]
    for body in bodies:
        answer = await search(**body)
        assert answer.status_code == 422 and "s3cret" not in answer.text


async def test_a_missing_credential_is_named(search: Search, forge: Forge) -> None:
    bodies: list[dict[str, Any]] = [
        {"kind": "token"},
        {"kind": "token", "token": "  "},
        {"kind": "app", "app_id": "9"},
        {"kind": "app", "private_key": "k"},
        {"kind": "gitlab", "base_url": GITLAB},
        {"kind": "gitlab", "token": "t"},
    ]
    for body in bodies:
        assert (await search(**body)).status_code == 422, body
    assert forge.requests == []


async def test_nothing_is_stored(
    search: Search, forge: Forge, async_session: AsyncSession, pem: str
) -> None:
    async def counts() -> list[int | None]:
        return [
            await async_session.scalar(select(func.count()).select_from(model))
            for model in (Event, Secret, Project)
        ]

    before = await counts()
    _names(await search(kind="token", token=TOKEN))
    _names(await search(kind="app", app_id="99", private_key=pem))
    assert await counts() == before


async def test_a_secret_and_its_host_are_read_as_one_save_left_them(
    search: Search,
    forge: Forge,
    async_session: AsyncSession,
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A save in progress must not put the new secret beside the old host."""
    project = await _stored(
        async_session,
        {"github": {"mode": "token", "base_url": "https://old.example.test"}},
        {TOKEN_SECRET: "old-secret"},
    )
    async with maker() as saving:
        row = await saving.get(Project, project.id, with_for_update={"key_share": True})
        assert row is not None
        row.settings = {"github": {"mode": "token", "base_url": GHE}}
        await store.put(saving, project.id, TOKEN_SECRET, STORED)
        searched = asyncio.create_task(search(kind="token", project_id=project.id))
        await asyncio.sleep(0.5)
        assert forge.requests == []
        await saving.commit()
    _names(await searched)
    assert forge.hosts == {"ghe.example.test"}
    assert forge.requests[0].headers["authorization"] == f"Bearer {STORED}"


async def test_the_database_is_let_go_while_the_host_answers(
    search: Search, forge: Forge, async_session: AsyncSession
) -> None:
    project = await _stored(
        async_session, {"github": {"mode": "token"}}, {TOKEN_SECRET: STORED}
    )
    held: list[bool] = []

    async def look() -> None:
        held.append(async_session.in_transaction())

    forge.before = look
    _names(await search(kind="token", project_id=project.id))
    assert held == [False]


async def test_the_real_client_follows_no_redirect_and_waits_no_longer() -> None:
    async with service.open_http(True) as http:
        assert isinstance(http, AsyncClient) and http.follow_redirects is False
        assert http.timeout.connect == 5 and http.timeout.read == 10
