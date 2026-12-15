"""A GitHub Enterprise Server project: its credentials go to its own checked host, and a project
with no server URL behaves as github.com always has."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.deps import github_proxy_http_dependency
from orchestrator.forge.host import github_host
from orchestrator.forge.hosts import HostRefused, checked_github_host
from orchestrator.github import client as client_module
from orchestrator.github.client import GITHUB_API_URL, GitHubClient
from orchestrator.github.connection import GitHubConnection, connection_for_project
from orchestrator.github.errors import AppCredentialError, TokenScopeNotGranted
from orchestrator.github.pool import GitHubPool
from orchestrator.settings import get_settings
from tests.api_harness import seed_connected

PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
GHES = "https://1.1.1.1"


def _connection(settings: dict[str, Any] | None = None, **fields: Any) -> GitHubConnection:
    return GitHubConnection(
        mode="app",
        app_id="7",
        private_key=SecretStr(_pem()),
        token=None,
        webhook_secret=None,
        bot_login="bot",
        installations={"acme": 2},
        host=github_host(settings),
        **fields,
    )


def _pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def multi_org(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("FACTORIAL_MULTI_ORG__ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- an empty server URL is github.com --------------------------------------------------------


def test_a_client_with_no_server_url_calls_api_github_com() -> None:
    client = GitHubClient(_connection({"github": {"mode": "app"}}))
    assert client.api_url == GITHUB_API_URL


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("master_key")
async def test_a_project_with_no_server_url_connects_to_github_com(
    async_session: AsyncSession,
) -> None:
    project = await seed_connected(async_session, f"acme/plain-{uuid4().hex[:8]}")
    connection = await connection_for_project(async_session, project)
    assert connection is not None
    assert connection.host.api_url == GITHUB_API_URL
    assert connection.host.ca_pem is None


# --- a refused host never gets a client -------------------------------------------------------


@pytest.mark.parametrize(
    "bag",
    [
        {"base_url": "http://ghe.example"},
        {"base_url": "https://10.0.0.5"},
        {"base_url": "https://ghe.example", "ca_bundle": "/etc/ssl/ghe.pem"},
    ],
)
async def test_multi_org_refuses_an_http_private_or_ca_path_host_at_client_build(
    bag: dict[str, str],
) -> None:
    with pytest.raises(HostRefused):
        await checked_github_host({"github": bag}, multi_org=True)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("master_key", "multi_org")
async def test_a_project_on_a_refused_host_has_no_connection_and_no_client(
    async_session: AsyncSession,
) -> None:
    project = await seed_connected(async_session, f"acme/ghes-{uuid4().hex[:8]}")
    project.settings = {"github": {"mode": "token", "base_url": "https://10.0.0.5"}}
    await async_session.flush()
    assert await connection_for_project(async_session, project) is None
    assert await GitHubPool().for_project(async_session, project) is None


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("master_key")
async def test_an_enterprise_project_connects_to_its_own_api_with_its_ca(
    async_session: AsyncSession,
) -> None:
    project = await seed_connected(async_session, f"acme/ghes-{uuid4().hex[:8]}")
    pem = _self_signed().strip()
    project.settings = {"github": {"mode": "token", "base_url": GHES, "ca_bundle": pem}}
    await async_session.flush()
    connection = await connection_for_project(async_session, project)
    assert connection is not None
    assert connection.host.api_url == f"{GHES}/api/v3"
    assert connection.host.ca_pem == pem


def test_the_pool_key_changes_with_the_host_and_the_ca() -> None:
    base = _connection(None)
    ghes = _connection({"github": {"base_url": GHES}})
    ghes_ca = _connection({"github": {"base_url": GHES, "ca_bundle": PEM}})
    assert len({base.fingerprint, ghes.fingerprint, ghes_ca.fingerprint}) == 3


def test_the_assistant_proxy_upstream_is_the_connection_s_host() -> None:
    open_client = github_proxy_http_dependency()
    client = open_client(_connection({"github": {"base_url": GHES}}))
    assert str(client.base_url).rstrip("/") == f"{GHES}/api/v3"


# --- the App's token mint on /api/v3 ----------------------------------------------------------


def _answering(
    monkeypatch: pytest.MonkeyPatch, status: int, permissions: dict[str, str]
) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            status,
            json={
                "token": "ghs_x",
                "expires_at": "2099-01-01T00:00:00Z",
                "permissions": permissions,
                "repository_selection": "selected",
            },
        )

    monkeypatch.setattr(
        client_module, "_pooled_transport", lambda _verify: httpx.MockTransport(answer)
    )
    return seen


async def test_the_mint_goes_to_the_enterprise_api_and_keeps_the_granted_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _answering(monkeypatch, 201, {"contents": "write"})
    client = GitHubClient(_connection({"github": {"base_url": GHES}}))

    with pytest.raises(TokenScopeNotGranted):
        await client.mint_run_token("acme/widgets", {"contents": "read"})

    [sent] = seen
    assert str(sent.url) == f"{GHES}/api/v3/app/installations/2/access_tokens"


async def test_a_refused_jwt_on_the_enterprise_mint_route_is_an_app_credential_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answering(monkeypatch, 401, {})
    client = GitHubClient(_connection({"github": {"base_url": GHES}}))

    with pytest.raises(AppCredentialError):
        await client.mint_run_token("acme/widgets", {"contents": "read"})


@pytest.mark.parametrize(
    ("path", "named"),
    [
        ("/app/installations/2/access_tokens", True),
        ("/api/v3/app/installations/2/access_tokens", True),
        ("/api/v3/repos/acme/widgets/installation", True),
        ("/evil/app/installations/2/access_tokens", False),
        ("/api/v3/app/installations/2/access_tokens/extra", False),
    ],
)
def test_the_mint_route_rule_is_anchored(path: str, named: bool) -> None:
    assert bool(client_module._APP_JWT_ROUTES.search(path)) is named


# --- links and media on the project's own server ----------------------------------------------


def test_every_link_of_an_enterprise_project_is_on_its_server() -> None:
    from orchestrator.adapters.registry import display_for_settings
    from orchestrator.api.services.inputs import blob_url
    from orchestrator.github.host import GitHubForge

    settings = {"github": {"base_url": GHES}}
    project: Any = SimpleNamespace(settings=settings, github_repo="acme/widgets")
    bundle: Any = SimpleNamespace(client=GitHubClient(_connection(settings)))
    assert GitHubForge(bundle).display.origin == GHES
    assert display_for_settings(None, settings).origin == GHES
    assert blob_url("acme/widgets", "abc", "a.md", project=project).startswith(f"{GHES}/")


def test_a_gitlab_display_follows_the_same_host_as_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator.adapters.registry import display_for_settings

    monkeypatch.setenv("FACTORIAL_GITLAB__BASE_URL", "https://gitlab.corp.example")
    get_settings.cache_clear()
    try:
        assert display_for_settings("gitlab", {}).origin == "https://gitlab.corp.example"
    finally:
        get_settings.cache_clear()


def test_uploads_on_an_enterprise_server_are_media() -> None:
    from orchestrator.github.media import embedded_media, media_refs

    uuid = "0123abcd-0123-4567-89ab-0123456789ab"
    text = f"![shot]({GHES}/user-attachments/assets/{uuid})"
    [ref] = media_refs(text, GHES)
    assert (ref.kind, ref.asset) == ("asset", uuid)
    assert media_refs(text) != (ref,)
    html = f'<img src="{GHES}/storage/user/1/files/{uuid}">'
    assert embedded_media(html, GHES)[uuid].url is not None
    assert embedded_media(html) == {}



# --- what an agent run is told ------------------------------------------------------------------


def _self_signed() -> str:
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ghe-test-ca")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


async def _granted(settings: dict[str, Any] | None) -> dict[str, str]:
    from datetime import UTC, datetime

    from orchestrator.github.host import GitHubForge

    client = GitHubClient(_connection(settings))

    async def mint(repo: str, permissions: Any) -> Any:
        return SimpleNamespace(token=SecretStr("ghs_run"), expires_at=None)

    client.mint_run_token = mint  # type: ignore[method-assign]
    bundle: Any = SimpleNamespace(client=client, bot_login="bot")
    granted = await GitHubForge(bundle).grant_run_secrets(
        "acme/widgets", 1, now=datetime.now(UTC), permissions={}
    )
    return {key: value.get_secret_value() for key, value in granted.items()}


async def test_an_enterprise_run_is_told_its_forge_host_and_ca() -> None:
    from orchestrator.forge.ca_file import CA_ENV_KEYS

    ca = _self_signed()
    granted = await _granted({"github": {"base_url": GHES, "ca_bundle": ca}})
    assert granted["GIT_FORGE"] == "github"
    assert granted["GIT_HTTP_HOST"] == "1.1.1.1"
    assert granted["GIT_API_URL"] == f"{GHES}/api/v3"
    with open(granted["SSL_CERT_FILE"]) as written:  # noqa: ASYNC230
        assert ca.strip() in written.read()
    assert {granted[key] for key in CA_ENV_KEYS} == {granted["SSL_CERT_FILE"]}


async def test_a_github_com_run_is_told_nothing_new() -> None:
    assert await _granted(None) == {"GH_TOKEN": "ghs_run", "FACTORIAL_BOT_LOGIN": "bot"}


def test_the_run_spec_names_the_enterprise_host() -> None:
    from orchestrator.worker.run_spec import forge_target
    from runtime.contract import ForgeTarget

    ghes = forge_target(github_host({"github": {"base_url": GHES}}))
    assert ghes == ForgeTarget(kind="github", git_host="1.1.1.1", api_url=f"{GHES}/api/v3")
    assert forge_target(github_host(None)) == ForgeTarget()
