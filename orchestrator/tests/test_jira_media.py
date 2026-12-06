"""Images in a Jira Data Center issue: an attachment is fetched by the path Jira names for it,
under the connection's token, and an image an author linked is fetched with no credential at
all, each hop checked first."""

from __future__ import annotations

import ssl
from collections.abc import Iterator

import httpx
import pytest
from pydantic import SecretStr

from orchestrator.github.media import (
    NOT_AN_IMAGE,
    Fetched,
    ItemRef,
    MediaLimits,
    MediaRef,
    MediaTransient,
    Unavailable,
)
from orchestrator.jira import client as jira_client
from orchestrator.jira.client import JiraClient, JiraSettings
from orchestrator.jira.host import JiraTracker
from orchestrator.jira.media import JiraMedia, attachment_images, jira_media_refs
from tests.jira_fake import BOT, JIRA_BASE, JIRA_TOKEN, JiraSite

pytestmark = pytest.mark.asyncio(loop_scope="session")

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_ITEM = ItemRef("issue", "ABC-1")


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[JiraSite]:
    site = JiraSite()
    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    yield site


def _client(base: str = JIRA_BASE) -> JiraClient:
    return JiraClient(JiraSettings(base_url=base, token=SecretStr(JIRA_TOKEN), account=BOT))


def _shot(base: str, attachment_id: object, name: str = "a.png") -> str:
    return f"{base}/secure/attachment/{attachment_id}/{name}"


def _ref(site: JiraSite, attachment_id: str) -> MediaRef:
    return jira_media_refs(f"![x]({_shot(site.base, attachment_id)})", site.base)[0]


async def test_an_attachment_url_reads_as_the_attachment() -> None:
    image_url = attachment_images(
        [
            {"id": "7", "filename": "a b.png"},
            {"id": "8", "filename": "twice.png"},
            {"id": "9", "filename": "twice.png"},
            {"id": "x1", "filename": "odd.png"},
            {"id": "²", "filename": "super.png"},
            "junk",
        ],
        JIRA_BASE,
    )

    assert image_url("a b.png") == f"{JIRA_BASE}/secure/attachment/7/a%20b.png"
    assert image_url("twice.png") is None
    assert image_url("odd.png") is None
    assert image_url("super.png") is None
    assert image_url("missing.png") is None
    assert attachment_images("junk", JIRA_BASE)("a b.png") is None


async def test_refs_find_attachments_and_external_images() -> None:
    shot = _shot(JIRA_BASE, 10001)
    text = (
        f"![a]({shot}) then ![b](https://8.8.8.8/x.png?sig=1) and ![a again]({shot}) "
        f"![c](ftp://8.8.8.8/x.png) ![d](/relative.png) ![e\\]1]({_shot(JIRA_BASE, 'abc')})"
    )

    refs = jira_media_refs(text, JIRA_BASE)

    assert refs == (
        MediaRef("asset", shot, "jira-attachment:10001"),
        MediaRef("external", "https://8.8.8.8/x.png", "https://8.8.8.8/x.png?sig=1"),
        MediaRef("external", _shot(JIRA_BASE, "abc"), _shot(JIRA_BASE, "abc")),
    )


@pytest.mark.parametrize(
    ("url", "base", "asset"),
    [
        (_shot(JIRA_BASE, 7), JIRA_BASE, "jira-attachment:7"),
        (_shot("https://acme.example/jira", 7), "https://acme.example/jira", "jira-attachment:7"),
        ("https://acme.example/other/x.png", "https://acme.example/jira", None),
        ("https://acme.example/jira/secure/attachment/../../x", "https://acme.example/jira", None),
        (_shot(JIRA_BASE, 7, ".."), JIRA_BASE, None),
        ("http://jira.acme.example/secure/attachment/7/a.png", JIRA_BASE, None),
        (_shot("https://jira.acme.example.evil.test", 7), JIRA_BASE, None),
    ],
)
async def test_only_the_site_s_attachment_path_is_an_asset(
    url: str, base: str, asset: str | None
) -> None:
    (ref,) = jira_media_refs(f"![x]({url})", base)

    assert (ref.kind, ref.asset) == (("asset", asset) if asset else ("external", url))


async def test_an_asset_is_fetched_by_the_path_jira_names(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured")
    shot = site.attach("ABC-1", "a b.png", PNG)
    ref = _ref(site, shot["id"])

    outcomes = await JiraMedia(_client()).resolve([(_ITEM, ref)])

    fetched = outcomes[0]
    assert isinstance(fetched, Fetched) and len(outcomes) == 1
    assert (fetched.ref, fetched.media_type, fetched.content) == (ref, "image/png", PNG)
    assert site.calls == [
        ("GET", f"/rest/api/2/attachment/{shot['id']}"),
        ("GET", f"/secure/attachment/{shot['id']}/a b.png"),
    ]


async def test_an_attachment_under_a_context_path_is_fetched_under_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = "https://acme.example/jira"
    site = JiraSite(base=base)
    monkeypatch.setattr(jira_client, "http_transport", site.transport)
    site.add("ABC-1", title="Pictured")
    shot = site.attach("ABC-1", "a.png", PNG)

    outcomes = await JiraMedia(_client(base)).resolve([(_ITEM, _ref(site, shot["id"]))])

    assert isinstance(outcomes[0], Fetched)
    assert site.calls[-1] == ("GET", f"/secure/attachment/{shot['id']}/a.png")


@pytest.mark.parametrize(
    "content",
    [
        "https://elsewhere.example/secure/attachment/{id}/a.png",
        "http://jira.acme.example/secure/attachment/{id}/a.png",
        f"{JIRA_BASE}/secure/attachment/999/a.png",
        f"{JIRA_BASE}/secure/attachment/{{id}}/../../../rest/api/2/myself",
        f"{JIRA_BASE}/secure/attachment/{{id}}/a.png?x=1",
        f"{JIRA_BASE}/secure/attachment/{{id}}/",
        f"{JIRA_BASE}/rest/api/2/myself",
        "a.png",
        None,
    ],
)
async def test_a_content_path_outside_the_attachment_is_not_fetched(
    site: JiraSite, content: str | None
) -> None:
    site.add("ABC-1", title="Pictured")
    shot = site.attach("ABC-1", "a.png", PNG)
    shot["content"] = content.replace("{id}", shot["id"]) if content else content

    outcomes = await JiraMedia(_client()).resolve([(_ITEM, _ref(site, shot["id"]))])

    assert outcomes == (Unavailable(_ref(site, shot["id"]), "not accessible"),)
    assert site.calls == [("GET", f"/rest/api/2/attachment/{shot['id']}")]


async def test_an_external_image_gets_no_token(site: JiraSite) -> None:
    seen: list[tuple[str, str | None]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization")))
        if request.url.path == "/moved.png":
            return httpx.Response(302, headers={"Location": "https://8.8.4.4/landed.png"})
        return httpx.Response(200, content=PNG)

    refs = jira_media_refs(
        "![a](https://8.8.8.8/x.png) ![b](https://8.8.8.8/moved.png) "
        "![c](http://127.0.0.1/inside.png)",
        JIRA_BASE,
    )

    outcomes = await JiraMedia(_client(), transport=httpx.MockTransport(answer)).resolve(
        [(_ITEM, ref) for ref in refs]
    )

    assert seen == [
        ("https://8.8.8.8/x.png", None),
        ("https://8.8.8.8/moved.png", None),
        ("https://8.8.4.4/landed.png", None),
    ]
    assert [type(outcome).__name__ for outcome in outcomes] == [
        "Fetched",
        "Fetched",
        "Unavailable",
    ]
    assert site.calls == []


async def test_an_external_image_behind_an_untrusted_certificate_is_unavailable(
    site: JiraSite,
) -> None:
    # No retry makes a certificate trusted, so the run goes ahead without the image.
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "8.8.4.4":
            raise httpx.ConnectError("connection refused", request=request)
        try:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed")
        except ssl.SSLCertVerificationError as exc:
            raise httpx.ConnectError("certificate verify failed", request=request) from exc

    media = JiraMedia(_client(), transport=httpx.MockTransport(answer))
    untrusted = jira_media_refs("![a](https://8.8.8.8/x.png)", JIRA_BASE)[0]
    refused = jira_media_refs("![b](https://8.8.4.4/x.png)", JIRA_BASE)[0]

    assert await media.resolve([(_ITEM, untrusted)]) == (Unavailable(untrusted, "not accessible"),)
    with pytest.raises(MediaTransient):
        await media.resolve([(_ITEM, refused)])


async def test_a_missing_attachment_is_unavailable(site: JiraSite) -> None:
    ref = jira_media_refs(f"![gone]({_shot(JIRA_BASE, 99999)})", JIRA_BASE)[0]

    missing = await JiraMedia(_client()).resolve([(_ITEM, ref)])
    site.revoke()
    refused = await JiraMedia(_client()).resolve([(_ITEM, ref)])

    assert missing == (Unavailable(ref, NOT_AN_IMAGE),)
    assert refused == (Unavailable(ref, "not accessible"),)


async def test_a_jira_failure_is_transient(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured")
    shot = site.attach("ABC-1", "a.png", PNG)
    site.throttle(5)

    with pytest.raises(MediaTransient) as raised:
        await JiraMedia(_client()).resolve([(_ITEM, _ref(site, shot["id"]))])

    assert JIRA_TOKEN not in str(raised.value)


async def test_limits_and_sniffing(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured")
    mb = 1024 * 1024
    big = site.attach("ABC-1", "big.png", PNG + b"\x00" * (2 * mb))
    half = [site.attach("ABC-1", f"half{n}.png", PNG + b"\x00" * (mb // 2)) for n in range(2)]
    text = site.attach("ABC-1", "notes.png", b"plain text, not an image")
    refs = {
        name: _ref(site, attachment["id"])
        for name, attachment in {
            "big": big,
            "half0": half[0],
            "half1": half[1],
            "text": text,
        }.items()
    }
    media = JiraMedia(_client(), limits=MediaLimits(image_bytes=mb, run_bytes=mb))
    one_image = JiraMedia(_client(), limits=MediaLimits(images=1))

    outcomes = await media.resolve(
        [(_ITEM, refs[name]) for name in ("big", "half0", "half1", "text")]
    )
    counted = await one_image.resolve([(_ITEM, refs["half0"]), (_ITEM, refs["half1"])])

    reasons = [getattr(outcome, "reason", None) for outcome in outcomes]
    assert reasons == ["over the 1 MB image limit", None, "over the 1 MB run limit", NOT_AN_IMAGE]
    assert isinstance(counted[0], Fetched)
    assert counted[1] == Unavailable(refs["half1"], "over the 1-image limit")


async def test_a_description_image_reaches_the_run_s_media(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured", body="See the shot.\n\n!shot.png|thumbnail!")
    shot = site.attach("ABC-1", "shot.png", PNG)
    tracker = JiraTracker(_client())

    issue = await tracker.ticket("ABC", "ABC-1")
    assert issue is not None
    refs = tracker.media_refs(issue.body)
    outcomes = await tracker.media("ABC")("ABC").resolve([(_ITEM, ref) for ref in refs])

    assert _shot(JIRA_BASE, shot["id"], "shot.png") in issue.body
    assert [ref.asset for ref in refs] == [f"jira-attachment:{shot['id']}"]
    assert isinstance(outcomes[0], Fetched) and outcomes[0].content == PNG


async def test_two_attachments_with_one_name_are_not_guessed(site: JiraSite) -> None:
    site.add("ABC-1", title="Pictured", body="See the shot.\n\n!shot.png!")
    site.attach("ABC-1", "shot.png", PNG)
    site.attach("ABC-1", "shot.png", PNG)

    issue = await JiraTracker(_client()).ticket("ABC", "ABC-1")

    assert issue is not None
    assert issue.body == "See the shot.\n\n(image: shot.png)"
    assert JiraTracker(_client()).media_refs(issue.body) == ()
