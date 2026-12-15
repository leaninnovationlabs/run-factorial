"""The Jira Data Center client: a Bearer token sent only under the site's own path, a pasted CA,
Jira's own words in an error and never the credential or a page, and a hold while Jira asks the
project to wait."""

from __future__ import annotations

import ssl
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from orchestrator.jira import client as jira_client
from orchestrator.jira.client import JiraClient, JiraError, JiraSettings, pooled_client
from orchestrator.settings import get_settings
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite, self_signed_ca, wiki_text

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _settings(token: str = JIRA_TOKEN, *, base: str = JIRA_BASE, ca: str = "") -> JiraSettings:
    return JiraSettings(base_url=base, token=SecretStr(token), account=BOT, ca_pem=ca)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[JiraSite]:
    site = JiraSite()
    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    yield site


def _answering(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    asked: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return answer(request)

    monkeypatch.setattr(jira_client, "http_transport", lambda: httpx.MockTransport(record))
    return asked


def _about(moment: datetime | None, seconds: int) -> bool:
    assert moment is not None
    expected = datetime.now(UTC) + timedelta(seconds=seconds)
    return abs((moment - expected).total_seconds()) < 5


async def test_the_token_is_a_bearer_header(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answering(monkeypatch, lambda _r: httpx.Response(200, json={"name": BOT}))

    me = await JiraClient(_settings()).get("/rest/api/2/myself")

    assert me == {"name": BOT}
    assert asked[0].headers["Authorization"] == f"Bearer {JIRA_TOKEN}"


async def test_a_wrong_token_is_refused(site: JiraSite) -> None:
    with pytest.raises(JiraError) as refused:
        await JiraClient(_settings("guess")).get("/rest/api/2/myself")

    assert refused.value.status == 401


async def test_a_context_path_prefixes_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    base = "https://acme.example/jira"
    site = JiraSite(base=base)
    site.add("ABC-1", title="One")
    shot = site.attach("ABC-1", "a.png", b"png")
    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    client = JiraClient(_settings(base=base))

    me = await client.get("/rest/api/2/myself")
    content = await client.get_bytes(f"/secure/attachment/{shot['id']}/a.png", max_bytes=10)

    assert me["name"] == BOT
    assert content == b"png"
    assert site.calls == [
        ("GET", "/rest/api/2/myself"),
        ("GET", f"/secure/attachment/{shot['id']}/a.png"),
    ]


async def test_a_401_page_is_never_quoted(site: JiraSite) -> None:
    site.revoke()

    with pytest.raises(JiraError) as raised:
        await JiraClient(_settings()).get("/rest/api/2/myself")

    assert raised.value.status == 401
    assert JIRA_TOKEN not in str(raised.value)
    assert "<html" not in str(raised.value)


async def test_an_error_names_jira_s_words_and_never_the_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter(
        [
            httpx.Response(
                400,
                json={
                    "errorMessages": ["Field 'labels' cannot be set."],
                    "errors": {"labels": "x"},
                },
            ),
            httpx.Response(401, text=f"bad credentials {JIRA_TOKEN}"),
            httpx.Response(500, text=f"<html><body>{JIRA_TOKEN}</body></html>"),
        ]
    )
    _answering(monkeypatch, lambda _request: next(answers))
    client = JiraClient(_settings())

    caught: list[JiraError] = []
    for _ in range(3):
        with pytest.raises(JiraError) as raised:
            await client.put("/rest/api/2/issue/ABC-1", {"fields": {"labels": []}})
        caught.append(raised.value)

    assert [error.status for error in caught] == [400, 401, 500]
    assert "Field 'labels' cannot be set." in caught[0].reason
    assert "labels: x" in caught[0].reason
    for error in caught:
        assert JIRA_TOKEN not in str(error) and JIRA_TOKEN not in error.reason
        assert len(error.reason) <= 300


@pytest.mark.parametrize(
    "path",
    [
        "/secure/admin/ViewApplicationProperties.jspa",
        "/rest/api/3/myself",
        "https://elsewhere.example/rest/api/2/myself",
        "/rest/api/2/../../plugins/servlet/x",
        "/secure/attachment/7/../../../rest/auth/1/session",
        "/rest/api/2/myself?x=1",
        "/rest/api/2/myself#x",
    ],
)
async def test_only_api_and_attachment_paths_are_sent(site: JiraSite, path: str) -> None:
    with pytest.raises(ValueError):
        await JiraClient(_settings()).get(path)

    assert site.calls == []


async def test_429_holds_for_retry_after(site: JiraSite) -> None:
    client = JiraClient(_settings())
    site.throttle(30)

    with pytest.raises(JiraError) as raised:
        await client.get("/rest/api/2/myself")

    assert raised.value.status == 429
    assert _about(client.backoff_until(), 30)


async def test_429_without_retry_after_holds_a_minute(site: JiraSite) -> None:
    client = JiraClient(_settings())
    site.throttle(None)

    with pytest.raises(JiraError):
        await client.get("/rest/api/2/myself")

    assert _about(client.backoff_until(), 60)


async def test_an_unreadable_retry_after_holds_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    _answering(monkeypatch, lambda _r: httpx.Response(429, headers={"Retry-After": "soon"}))
    client = JiraClient(_settings())

    with pytest.raises(JiraError):
        await client.get("/rest/api/2/myself")

    assert _about(client.backoff_until(), 60)


async def test_retry_after_is_capped_at_an_hour(site: JiraSite) -> None:
    client = JiraClient(_settings())
    site.throttle(999999)

    with pytest.raises(JiraError):
        await client.get("/rest/api/2/myself")

    assert _about(client.backoff_until(), 3600)


async def test_503_with_retry_after_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(
        [
            httpx.Response(503, text="busy"),
            httpx.Response(503, headers={"Retry-After": "45"}, text="busy"),
        ]
    )
    _answering(monkeypatch, lambda _request: next(answers))
    client = JiraClient(_settings())

    with pytest.raises(JiraError):
        await client.get("/rest/api/2/myself")
    unheld = client.backoff_until()
    with pytest.raises(JiraError):
        await client.get("/rest/api/2/myself")

    assert unheld is None
    assert _about(client.backoff_until(), 45)


async def test_the_client_retries_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answering(monkeypatch, lambda _r: httpx.Response(429, headers={"Retry-After": "1"}))

    with pytest.raises(JiraError):
        await JiraClient(_settings()).get("/rest/api/2/myself")

    assert [request.url.path for request in asked] == ["/rest/api/2/myself"]


async def test_a_204_is_none(site: JiraSite) -> None:
    site.add("ABC-1", title="One", body=wiki_text("Body."))

    written = await JiraClient(_settings()).put(
        "/rest/api/2/issue/ABC-1", {"fields": {"labels": ["factorial:new"]}}
    )

    assert written is None
    assert site.issues["ABC-1"].labels == ["factorial:new"]


async def test_bytes_stop_at_the_limit(site: JiraSite) -> None:
    site.add("ABC-1", title="One")
    small = site.attach("ABC-1", "small.png", b"x" * 10)
    large = site.attach("ABC-1", "large.png", b"x" * 100)
    client = JiraClient(_settings())

    read = await client.get_bytes(f"/secure/attachment/{small['id']}/small.png", max_bytes=50)
    with pytest.raises(JiraError) as raised:
        await client.get_bytes(f"/secure/attachment/{large['id']}/large.png", max_bytes=50)

    assert read == b"x" * 10
    assert raised.value.status == 413


async def test_a_redirect_is_an_error_not_an_empty_body(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answering(
        monkeypatch,
        lambda _r: httpx.Response(302, headers={"Location": "https://elsewhere.example/a.png"}),
    )

    with pytest.raises(JiraError) as raised:
        await JiraClient(_settings()).get_bytes("/secure/attachment/7/a.png", max_bytes=50)

    assert raised.value.status == 302
    assert len(asked) == 1


@pytest.mark.parametrize("method", ["get", "post", "put"])
async def test_a_redirect_to_a_call_is_an_error_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    # An empty answer reads as no comments and no labels, which would release a parked ticket.
    _answering(
        monkeypatch, lambda _r: httpx.Response(302, headers={"Location": "https://sso.example/"})
    )
    client = JiraClient(_settings())
    call = (
        client.get("/rest/api/2/issue/ABC-1/comment")
        if method == "get"
        else getattr(client, method)("/rest/api/2/issue/ABC-1", {"fields": {}})
    )

    with pytest.raises(JiraError) as raised:
        await call

    assert raised.value.status == 302


async def test_an_unreachable_site_is_a_jira_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _answering(monkeypatch, refuse)

    with pytest.raises(JiraError) as raised:
        await JiraClient(_settings()).get("/rest/api/2/myself")

    assert raised.value.status is None
    assert JIRA_TOKEN not in str(raised.value)


async def test_an_untrusted_certificate_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def untrusted(request: httpx.Request) -> httpx.Response:
        try:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed")
        except ssl.SSLCertVerificationError as exc:
            raise httpx.ConnectError("certificate verify failed", request=request) from exc

    _answering(monkeypatch, untrusted)

    with pytest.raises(JiraError) as raised:
        await JiraClient(_settings()).get("/rest/api/2/myself")

    assert raised.value.status is None
    assert raised.value.reason == "Jira's HTTPS certificate is not trusted"


async def test_a_pasted_ca_is_added_to_the_system_cas() -> None:
    pem = self_signed_ca()

    with_ca = jira_client.tls_verify(_settings(ca=pem))
    without = jira_client.tls_verify(_settings())

    assert isinstance(with_ca, ssl.SSLContext)
    subjects = [str(ca.get("subject")) for ca in with_ca.get_ca_certs()]
    assert any("'commonName', 'Acme Private CA'" in subject for subject in subjects)
    assert without is True


def _trusted(verify: ssl.SSLContext | bool) -> list[bytes]:
    assert isinstance(verify, ssl.SSLContext)
    return verify.get_ca_certs(binary_form=True)


def _write_bundle(path: Path, pem: str) -> None:
    """With the line `openssl pkcs7 -print_certs` writes above each certificate."""
    path.write_text(f"subject=CN = Acme Private CA\n{pem}")


@pytest.fixture
def deployment_ca(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The path the operator's extra CAs are named at; a test writes the file or leaves it out."""
    bundle = tmp_path / "ca-bundle.pem"
    monkeypatch.setenv("FACTORIAL_GITLAB__CA_BUNDLE", str(bundle))
    get_settings.cache_clear()
    yield bundle
    get_settings.cache_clear()


async def test_the_deployment_s_cas_are_trusted_with_or_without_a_pasted_one(
    deployment_ca: Path,
) -> None:
    operator, pasted = self_signed_ca(), self_signed_ca()
    _write_bundle(deployment_ca, operator)

    alone = _trusted(jira_client.tls_verify(_settings()))
    both = _trusted(jira_client.tls_verify(_settings(ca=pasted)))

    assert ssl.PEM_cert_to_DER_cert(operator) in alone
    assert {ssl.PEM_cert_to_DER_cert(pem) for pem in (operator, pasted)} <= set(both)


async def test_a_deployment_ca_file_that_is_missing_leaves_the_other_cas(
    deployment_ca: Path,
) -> None:
    pasted = self_signed_ca()

    assert jira_client.tls_verify(_settings()) is True
    assert ssl.PEM_cert_to_DER_cert(pasted) in _trusted(
        jira_client.tls_verify(_settings(ca=pasted))
    )


async def test_the_pool_reuses_a_client_until_the_token_changes(site: JiraSite) -> None:
    first = await pooled_client(9001, _settings())
    again = await pooled_client(9001, _settings())
    await first.get("/rest/api/2/myself")

    renewed = await pooled_client(9001, _settings("renewed"))

    assert again is first
    assert renewed is not first
    assert first.closed
