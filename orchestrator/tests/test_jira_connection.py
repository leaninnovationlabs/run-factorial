"""Jira Data Center's connection: a base URL, a personal access token and any private CA, asked
of Jira before anything is stored, and a client built from them only when the address, the
token's user and the token are all known."""

from __future__ import annotations

import ssl
from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.connection import ConnectionRefused
from orchestrator.db.models import Project, TicketSource
from orchestrator.forge import hosts
from orchestrator.forge.hosts import MAX_CA_CHARS
from orchestrator.jira import client as jira_client
from orchestrator.jira import connection as jira_connection_module
from orchestrator.jira.client import (
    JIRA_ACCESS_TOKEN,
    JIRA_WEBHOOK_SECRET,
    JiraError,
    JiraSettings,
)
from orchestrator.jira.connection import (
    JIRA_SETTINGS,
    check_jira_bag,
    connect_jira,
    jira_connection,
)
from orchestrator.secrets import store
from orchestrator.settings import get_settings
from tests.api_harness import seed_project
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite, self_signed_ca, serve

pytestmark = pytest.mark.asyncio(loop_scope="session")

_GIVEN: dict[str, object] = {"base_url": JIRA_BASE}
_HOOK = "hook-secret"
_CREDENTIALS = {JIRA_ACCESS_TOKEN: SecretStr(JIRA_TOKEN), JIRA_WEBHOOK_SECRET: SecretStr(_HOOK)}


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[JiraSite]:
    site = JiraSite()
    serve(site, monkeypatch)
    yield site


def _refusing(failure: Exception) -> Callable[..., Awaitable[str]]:
    async def refused(raw: str, **kwargs: Any) -> str:
        raise failure

    return refused


def _answering(answer: Callable[[httpx.Request], httpx.Response]) -> Callable[[], Any]:
    return lambda: httpx.MockTransport(answer)


def _untrusted(request: httpx.Request) -> httpx.Response:
    try:
        raise ssl.SSLCertVerificationError(1, "certificate verify failed")
    except ssl.SSLCertVerificationError as exc:
        raise httpx.ConnectError("certificate verify failed", request=request) from exc


async def _on_jira(session: AsyncSession, bag: Mapping[str, object] | None = None) -> Project:
    project = await seed_project(session)
    session.add(TicketSource(project_id=project.id, kind="jira", external_ref="ABC"))
    if bag is not None:
        project.settings = {**(project.settings or {}), "jira": dict(bag)}
    await session.flush()
    return project


async def test_the_form_asks_for_the_address_the_issue_type_the_transition_and_a_ca() -> None:
    fields = {field.name: field for field in JIRA_SETTINGS.fields}

    assert JIRA_SETTINGS.key == "jira"
    assert [(name, field.kind, field.required) for name, field in fields.items()] == [
        ("base_url", "url", True),
        ("issue_type", "text", False),
        ("close_transition", "text", False),
        ("ca_pem", "pem", False),
    ]
    assert fields["issue_type"].default == "Task"
    assert fields["base_url"].help == (
        "The address you open Jira at, with its path if it has one, such as "
        "https://jira.example.com or https://example.com/jira."
    )


async def test_connect_keeps_the_token_s_username(site: JiraSite) -> None:
    bag = check_jira_bag({**_GIVEN, "base_url": f"{JIRA_BASE}/", "token": JIRA_TOKEN})

    connected = await connect_jira(bag, _CREDENTIALS)

    assert connected == {**_GIVEN, "account": "factorial-bot"}
    assert site.calls == [("GET", "/rest/api/2/serverInfo"), ("GET", "/rest/api/2/myself")]


async def test_a_context_path_is_kept() -> None:
    assert check_jira_bag({"base_url": "https://acme.example/jira/"})["base_url"] == (
        "https://acme.example/jira"
    )


async def test_a_query_is_refused() -> None:
    with pytest.raises(ValueError):
        check_jira_bag({"base_url": "https://acme.example/jira?os_authType=basic"})


@pytest.mark.parametrize(
    "given",
    [
        {"base_url": "https://jira.acme.example#top"},
        {"base_url": "ftp://jira.acme.example"},
        {"base_url": "https://me@jira.acme.example"},
        {"base_url": "https://127.0.0.1"},
        {"base_url": "jira.acme.example"},
        {"base_url": ""},
        {"base_url": 12},
        {},
    ],
    ids=["fragment", "ftp", "user", "loopback", "no-scheme", "empty", "number", "missing"],
)
async def test_a_base_url_jira_is_not_at_is_refused(given: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        check_jira_bag(given)


@pytest.mark.parametrize(
    "given",
    [
        {"issue_type": "t" * 101},
        {"issue_type": "Task\nBug"},
        {"close_transition": ["Done"]},
        {"ca_pem": 12},
    ],
    ids=["long-type", "two-lines", "transition-list", "ca-number"],
)
async def test_a_bag_with_a_bad_field_is_refused(given: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        check_jira_bag({**_GIVEN, **given})


async def test_a_bag_keeps_only_its_fields() -> None:
    pem = self_signed_ca()
    given = {
        **_GIVEN,
        "issue_type": " Bug ",
        "close_transition": "",
        "ca_pem": f"\n{pem}\n",
        "account": BOT,
        "token": JIRA_TOKEN,
        "email": "bot@acme.example",
    }

    assert check_jira_bag(given) == {
        **_GIVEN,
        "issue_type": "Bug",
        "ca_pem": pem.strip(),
        "account": BOT,
    }
    assert check_jira_bag({**_GIVEN, "ca_pem": "  "}) == _GIVEN
    with pytest.raises(ValueError):
        check_jira_bag([JIRA_BASE])


async def test_a_ca_that_does_not_load_is_refused() -> None:
    with pytest.raises(ValueError, match="certificate authority is not a readable PEM"):
        check_jira_bag({**_GIVEN, "ca_pem": "-----BEGIN CERTIFICATE-----\nnope\n"})


async def test_a_ca_too_long_is_refused() -> None:
    with pytest.raises(ValueError, match="certificate authority is too long"):
        check_jira_bag({**_GIVEN, "ca_pem": "x" * (MAX_CA_CHARS + 1)})


@pytest.mark.parametrize("account", ['a"b', "a\\b", "a\nb", "a\u2028b", "", "x" * 256, 7])
async def test_an_account_that_is_not_a_username_is_refused(account: object) -> None:
    with pytest.raises(ValueError):
        check_jira_bag({**_GIVEN, "account": account})


async def test_connect_asks_jira_trusting_the_pasted_ca(
    site: JiraSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = self_signed_ca()
    trusted: list[str] = []

    def recording(settings: JiraSettings) -> bool:
        trusted.append(settings.ca_pem)
        return True

    monkeypatch.setattr(jira_client, "tls_verify", recording)

    await connect_jira(check_jira_bag({**_GIVEN, "ca_pem": pem}), _CREDENTIALS)

    assert trusted == [pem.strip()]


async def test_a_cloud_site_is_refused(site: JiraSite) -> None:
    site.deployment = "Cloud"

    with pytest.raises(ConnectionRefused) as raised:
        await connect_jira(check_jira_bag(_GIVEN), _CREDENTIALS)

    assert str(raised.value) == (
        "This is a Jira Cloud site. Factorial connects to Jira Data Center."
    )
    assert site.calls == [("GET", "/rest/api/2/serverInfo")]


async def test_a_refused_token_is_refused_without_echoing_it(site: JiraSite) -> None:
    wrong = {**_CREDENTIALS, JIRA_ACCESS_TOKEN: SecretStr("wrong-token-value")}

    with pytest.raises(ConnectionRefused) as raised:
        await connect_jira(check_jira_bag(_GIVEN), wrong)

    assert str(raised.value) == "Jira refused the personal access token."
    assert "wrong-token-value" not in str(raised.value)


async def test_connect_needs_a_token(site: JiraSite) -> None:
    with pytest.raises(ConnectionRefused):
        await connect_jira(check_jira_bag(_GIVEN), {JIRA_ACCESS_TOKEN: SecretStr("  ")})

    assert site.calls == []


async def test_connect_needs_the_user_jira_names(
    site: JiraSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = httpx.Response(200, json={"deploymentType": "Server"})
    answers = {
        "nameless": httpx.Response(200, json={"displayName": "Bot"}),
        "quoted": httpx.Response(200, json={"name": 'bot"'}),
        "missing": httpx.Response(404, json={"errorMessages": ["Not found."]}),
        "down": httpx.Response(500, json={"errorMessages": ["Internal error."]}),
    }
    outcomes: dict[str, str] = {}
    for name, answer in answers.items():

        def respond(request: httpx.Request, answer: httpx.Response = answer) -> httpx.Response:
            return server if request.url.path.endswith("/serverInfo") else answer

        monkeypatch.setattr(jira_client, "http_transport", _answering(respond))
        try:
            await connect_jira(check_jira_bag(_GIVEN), _CREDENTIALS)
        except (ConnectionRefused, JiraError) as exc:
            outcomes[name] = f"{type(exc).__name__}: {exc}"

    assert outcomes == {
        "nameless": "ConnectionRefused: Jira did not say which user the token belongs to.",
        "quoted": "ConnectionRefused: Jira did not say which user the token belongs to.",
        "missing": f"ConnectionRefused: No Jira Data Center answers at {JIRA_BASE}.",
        "down": "JiraError: Jira answered 500: Internal error.",
    }


async def test_an_untrusted_certificate_is_a_refusal_that_says_what_to_do(
    site: JiraSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jira_client, "http_transport", _answering(_untrusted))

    with pytest.raises(ConnectionRefused) as raised:
        await connect_jira(check_jira_bag(_GIVEN), _CREDENTIALS)

    assert str(raised.value) == (
        "Jira's HTTPS certificate is not trusted. Paste the certificate authority that signed it."
    )


async def test_a_private_address_is_refused_under_multi_org_and_allowed_on_one_organization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = {"base_url": "https://10.0.0.5/jira"}
    plain = {"base_url": "http://jira.acme.example"}

    one_organization = [check_jira_bag(private), check_jira_bag(plain)]
    monkeypatch.setenv("FACTORIAL_MULTI_ORG__ENABLED", "true")
    get_settings.cache_clear()
    try:
        for bag in (private, plain):
            with pytest.raises(ValueError):
                check_jira_bag(bag)
        with pytest.raises(ConnectionRefused):
            await connect_jira(private, _CREDENTIALS)
    finally:
        get_settings.cache_clear()

    assert one_organization == [private, plain]


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_no_client_without_a_token_or_a_username(
    site: JiraSite, async_session: AsyncSession
) -> None:
    bare = await _on_jira(async_session)
    unconnected = await _on_jira(async_session, dict(_GIVEN))
    await store.put(async_session, unconnected.id, JIRA_ACCESS_TOKEN, JIRA_TOKEN)
    tokenless = await _on_jira(async_session, {**_GIVEN, "account": BOT})
    refused = await _on_jira(async_session, {"base_url": "https://127.0.0.1", "account": BOT})
    await store.put(async_session, refused.id, JIRA_ACCESS_TOKEN, JIRA_TOKEN)

    found = [
        await jira_connection(async_session, project)
        for project in (bare, unconnected, tokenless, refused)
    ]

    assert found == [None, None, None, None]
    assert site.calls == []


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_the_address_is_checked_before_jira_is_asked(
    site: JiraSite, monkeypatch: pytest.MonkeyPatch, async_session: AsyncSession
) -> None:
    project = await _on_jira(async_session, {**_GIVEN, "account": BOT})
    await store.put(async_session, project.id, JIRA_ACCESS_TOKEN, JIRA_TOKEN)
    outcomes: list[str] = []
    for failure in (hosts.HostRefused("it names a private address"), hosts.HostLookupFailed()):
        monkeypatch.setattr(jira_connection_module, "check_base_url", _refusing(failure))
        try:
            await connect_jira(check_jira_bag(_GIVEN), _CREDENTIALS)
        except (ConnectionRefused, JiraError) as exc:
            outcomes.append(f"{type(exc).__name__}: {exc}")
    monkeypatch.setattr(
        jira_connection_module, "check_base_url", _refusing(hosts.HostRefused("private"))
    )
    refused = await jira_connection(async_session, project)

    assert outcomes == [
        "ConnectionRefused: it names a private address",
        "JiraError: the Jira site's name could not be looked up",
    ]
    assert refused is None
    assert site.calls == []


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_building_a_client_calls_nothing(
    site: JiraSite, async_session: AsyncSession
) -> None:
    pem = self_signed_ca()
    bag = {
        "base_url": "https://acme.example/jira",
        "issue_type": "Bug",
        "close_transition": "Ship",
        "ca_pem": pem,
        "account": BOT,
    }
    project = await _on_jira(async_session, bag)
    await store.put(async_session, project.id, JIRA_ACCESS_TOKEN, JIRA_TOKEN)

    client = await jira_connection(async_session, project)

    assert client is not None
    settings = client.settings
    assert (settings.base_url, settings.account, settings.ca_pem) == (
        "https://acme.example/jira",
        BOT,
        pem.strip(),
    )
    assert (settings.issue_type, settings.close_transition) == ("Bug", "Ship")
    assert settings.token.get_secret_value() == JIRA_TOKEN
    assert site.calls == []


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_the_put_route_connects_a_jira_project(
    site: JiraSite, client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_jira(async_session)
    values = {JIRA_ACCESS_TOKEN: JIRA_TOKEN, JIRA_WEBHOOK_SECRET: _HOOK}

    saved = await client.put(
        f"/api/projects/{project.id}/tracker-connection",
        headers=auth,
        json={"settings": {**_GIVEN, "issue_type": "Bug"}, "values": values},
    )
    shown = await client.get(f"/api/projects/{project.id}", headers=auth)

    assert saved.status_code == 200, saved.text
    await async_session.refresh(project)
    assert project.settings["jira"] == {**_GIVEN, "issue_type": "Bug", "account": BOT}
    for name, value in values.items():
        stored = await store.get(async_session, project.id, name)
        assert stored is not None and stored.get_secret_value() == value
    assert JIRA_TOKEN not in saved.text and _HOOK not in saved.text
    assert saved.json()["webhook_url"].endswith(f"/webhooks/trackers/jira/projects/{project.id}")
    assert shown.status_code == 200, shown.text
    assert shown.json()["tracker"] == {
        "kind": "jira",
        "name": "Jira",
        "ticket_noun": "issue",
        "ticket_url": f"{JIRA_BASE}/browse/{{key}}",
        "new_ticket_url": f"{JIRA_BASE}/secure/CreateIssue!default.jspa",
    }


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_a_refused_token_stores_nothing(
    site: JiraSite, client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_jira(async_session)
    values = {JIRA_ACCESS_TOKEN: "wrong-token-value", JIRA_WEBHOOK_SECRET: _HOOK}

    refused = await client.put(
        f"/api/projects/{project.id}/tracker-connection",
        headers=auth,
        json={"settings": _GIVEN, "values": values},
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "Jira refused the personal access token."
    assert "wrong-token-value" not in refused.text and "<html" not in refused.text
    for name in values:
        assert await store.get(async_session, project.id, name) is None
    await async_session.refresh(project)
    assert "jira" not in (project.settings or {})


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_an_untrusted_certificate_is_refused_at_the_route(
    site: JiraSite,
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    auth: dict[str, str],
    async_session: AsyncSession,
) -> None:
    project = await _on_jira(async_session)
    monkeypatch.setattr(jira_client, "http_transport", _answering(_untrusted))

    refused = await client.put(
        f"/api/projects/{project.id}/tracker-connection",
        headers=auth,
        json={
            "settings": _GIVEN,
            "values": {JIRA_ACCESS_TOKEN: JIRA_TOKEN, JIRA_WEBHOOK_SECRET: _HOOK},
        },
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == (
        "Jira's HTTPS certificate is not trusted. Paste the certificate authority that signed it."
    )
    assert await store.get(async_session, project.id, JIRA_ACCESS_TOKEN) is None


@pytest.mark.postgres
@pytest.mark.usefixtures("master_key")
async def test_a_jira_project_without_a_base_url_shows_no_links(
    site: JiraSite, client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_jira(async_session)

    shown = await client.get(f"/api/projects/{project.id}", headers=auth)
    tickets = await client.get(f"/api/projects/{project.id}/tickets", headers=auth)
    readiness = await client.get(f"/api/projects/{project.id}/readiness", headers=auth)

    assert shown.status_code == 200, shown.text
    assert shown.json()["tracker"] is None
    assert tickets.status_code == 200, tickets.text
    assert readiness.status_code == 200, readiness.text
    [row] = [row for row in readiness.json()["readiness"] if row["key"] == "tracker"]
    assert (row["state"], row["summary"]) == ("blocked", "not connected")
    assert site.calls == []
