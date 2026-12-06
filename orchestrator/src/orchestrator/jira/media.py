"""Images in Jira Data Center issue text.

Wiki markup names an image by file name (`!shot.png|thumbnail!`), so the reader matches the name
to the one attachment of the issue that has it and writes the image as
`![shot.png](<base_url>/secure/attachment/<id>/<quoted name>)`. Such an image is fetched by id:
this module reads the attachment's metadata at `/rest/api/2/attachment/<id>`, and fetches its
`content` under the connection's token only when that names a file under
`<base_url>/secure/attachment/<id>/`. Any other image URL in the text, the connection's own host
included, is one an author wrote: it is fetched with no credential at all, each hop is checked
first (`hosts.check_fetch_url`), and redirects are followed by hand. The worker decides which
images a run may receive (`worker/attachments.py`); this module fetches what it is told.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Final
from urllib.parse import quote, urljoin

import httpx

from orchestrator.forge.hosts import HostLookupFailed, HostRefused, check_fetch_url
from orchestrator.github.media import (
    NOT_AN_IMAGE,
    UNEXPECTED_REDIRECT,
    Fetched,
    ItemRef,
    MediaLimits,
    MediaRef,
    MediaTransient,
    Unavailable,
    bare,
    sniff,
)
from orchestrator.jira.client import JiraClient, JiraError, untrusted_certificate
from orchestrator.jira.wiki import ImageUrl

__all__ = ["JiraMedia", "attachment_images", "jira_media_refs"]

_ASSET: Final = "jira-attachment:"
_ATTACHMENTS: Final = "/secure/attachment/"
_METADATA: Final = "/rest/api/2/attachment/"
_ID: Final = re.compile(r"[0-9]{1,20}")
#: An attachment's file, as the last segment of its path.
_FILE: Final = re.compile(r"[^/?#\\\s]+")
#: A Markdown image's destination; the alt may hold escaped brackets, as the reader writes them.
_MARKDOWN_IMAGE: Final = re.compile(r"!\[(?:[^\]\\]|\\.){0,1024}\]\(\s*<?([^)\s>]{1,4096})")
_MAX_REDIRECTS: Final = 5
_NOT_ACCESSIBLE: Final = "not accessible"


def attachment_images(attachments: object, base_url: str) -> ImageUrl:
    """An image's file name -> the issue's one attachment with that name. A name two
    attachments share is not guessed."""
    ids: dict[str, list[str]] = {}
    for attachment in attachments if isinstance(attachments, list) else []:
        if not isinstance(attachment, dict):
            continue
        name, number = attachment.get("filename"), str(attachment.get("id") or "")
        if isinstance(name, str) and name and _ID.fullmatch(number):
            ids.setdefault(name, []).append(number)

    def image_url(target: str) -> str | None:
        found = ids.get(target)
        if found is None or len(found) != 1:
            return None
        return f"{base_url}{_ATTACHMENTS}{found[0]}/{quote(target, safe='')}"

    return image_url


def jira_media_refs(text: str, base_url: str) -> tuple[MediaRef, ...]:
    """The images `text` links, in order and once each: an attachment of the connection's own
    site as an asset, any other http or https image as external."""
    attachment = re.compile(re.escape(f"{base_url}{_ATTACHMENTS}") + r"([0-9]{1,20})/(.+)")
    refs: list[MediaRef] = []
    seen: set[str] = set()
    for match in _MARKDOWN_IMAGE.finditer(text):
        url = match.group(1)
        own = attachment.fullmatch(url)
        if own is not None and _is_file(own.group(2)):
            ref = MediaRef("asset", url, f"{_ASSET}{own.group(1)}")
        elif url.startswith(("http://", "https://")):
            ref = MediaRef("external", bare(url), url)
        else:
            continue
        if ref.asset not in seen:
            seen.add(ref.asset)
            refs.append(ref)
    return tuple(refs)


def _is_file(name: str) -> bool:
    return _FILE.fullmatch(name) is not None and name not in (".", "..")


class JiraMedia:
    """`MediaSource` for one Jira connection."""

    def __init__(
        self,
        client: JiraClient,
        *,
        limits: MediaLimits | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = client
        self._limits = limits or MediaLimits()
        self._transport = transport

    async def resolve(
        self, wanted: Sequence[tuple[ItemRef, MediaRef]]
    ) -> tuple[Fetched | Unavailable | None, ...]:
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                follow_redirects=False,
                timeout=httpx.Timeout(15.0, connect=5.0),
            ) as http:
                return await self._resolve(http, wanted)
        except TimeoutError as exc:
            raise MediaTransient("Jira image fetch overran its budget") from exc

    async def _resolve(
        self, http: httpx.AsyncClient, wanted: Sequence[tuple[ItemRef, MediaRef]]
    ) -> tuple[Fetched | Unavailable | None, ...]:
        out: list[Fetched | Unavailable | None] = []
        count = 0
        total = 0
        for _item, ref in wanted:
            if count >= self._limits.images:
                out.append(Unavailable(ref, f"over the {self._limits.images}-image limit"))
                continue
            if ref.asset.startswith(_ASSET):
                outcome = await self._attachment(ref)
            else:
                outcome = await self._external(http, ref)
            if isinstance(outcome, Fetched):
                if total + len(outcome.content) > self._limits.run_bytes:
                    outcome = Unavailable(
                        ref, f"over the {self._limits.run_bytes // (1024 * 1024)} MB run limit"
                    )
                else:
                    count += 1
                    total += len(outcome.content)
            out.append(outcome)
        return tuple(out)

    async def _attachment(self, ref: MediaRef) -> Fetched | Unavailable:
        number = ref.asset.removeprefix(_ASSET)
        if not _ID.fullmatch(number):
            return Unavailable(ref, NOT_AN_IMAGE)
        try:
            metadata = await self._client.get(f"{_METADATA}{number}")
            path = self._content_path(metadata, number)
            if path is None:
                return Unavailable(ref, _NOT_ACCESSIBLE)
            content = await self._client.get_bytes(path, max_bytes=self._limits.image_bytes)
        except JiraError as exc:
            if exc.status == 413:
                return self._too_large(ref)
            if exc.status in {401, 403}:
                return Unavailable(ref, _NOT_ACCESSIBLE)
            if exc.status == 404:
                return Unavailable(ref, NOT_AN_IMAGE)
            raise MediaTransient(f"downloading Jira attachment {number} failed: {exc}") from None
        return self._image(ref, content)

    def _content_path(self, metadata: object, number: str) -> str | None:
        """The path of the attachment's file, when Jira names one under this attachment's own
        directory of the connection's site; None for anything else, which is not fetched."""
        content = metadata.get("content") if isinstance(metadata, dict) else None
        own = f"{self._client.settings.base_url}{_ATTACHMENTS}{number}/"
        if not isinstance(content, str) or not content.startswith(own):
            return None
        name = content.removeprefix(own)
        return f"{_ATTACHMENTS}{number}/{name}" if _is_file(name) else None

    async def _external(self, http: httpx.AsyncClient, ref: MediaRef) -> Fetched | Unavailable:
        target = ref.origin
        # Never with the connection's credential, which an author's link must not be able to
        # send anywhere; redirects are followed here so that each hop is checked.
        for _hop in range(_MAX_REDIRECTS + 1):
            try:
                await check_fetch_url(target)
            except HostRefused:
                return Unavailable(ref, _NOT_ACCESSIBLE)
            except HostLookupFailed as exc:
                raise MediaTransient(f"looking up {bare(target)} failed: {exc}") from None
            try:
                response = await http.get(target)
            except httpx.TransportError as exc:
                if untrusted_certificate(exc):
                    return Unavailable(ref, _NOT_ACCESSIBLE)
                raise MediaTransient(
                    f"downloading {bare(target)} failed: {type(exc).__name__}"
                ) from None
            location = response.headers.get("location")
            if not (response.is_redirect and location):
                break
            target = urljoin(target, location)
        else:
            return Unavailable(ref, UNEXPECTED_REDIRECT)
        if response.status_code in {401, 403, 404}:
            reason = NOT_AN_IMAGE if response.status_code == 404 else _NOT_ACCESSIBLE
            return Unavailable(ref, reason)
        if response.status_code >= 400:
            raise MediaTransient(f"downloading {bare(target)} failed: HTTP {response.status_code}")
        if len(response.content) > self._limits.image_bytes:
            return self._too_large(ref)
        return self._image(ref, response.content)

    def _too_large(self, ref: MediaRef) -> Unavailable:
        return Unavailable(
            ref, f"over the {self._limits.image_bytes // (1024 * 1024)} MB image limit"
        )

    @staticmethod
    def _image(ref: MediaRef, content: bytes) -> Fetched | Unavailable:
        media_type = sniff(content)
        if media_type is None:
            return Unavailable(ref, NOT_AN_IMAGE)
        return Fetched(ref, media_type, content, hashlib.sha256(content).hexdigest())
