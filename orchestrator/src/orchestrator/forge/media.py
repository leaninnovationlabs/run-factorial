"""The image types every code host and tracker shares when it fetches media for an agent run
(design.md §7.11): what a link names, what a download yields, and the limits on both.

Every exception message is built from `bare()` URLs, so no signature or token reaches a log or a
recorded error.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Final, Literal
from urllib.parse import urljoin, urlsplit

import httpx

from orchestrator.forge.hosts import HostLookupFailed, HostRefused, check_fetch_url

__all__ = [
    "CAMO_HOST",
    "HTML_IMAGE",
    "LEGACY_HOST",
    "NOT_AN_IMAGE",
    "SIGNED_HOST",
    "UNEXPECTED_REDIRECT",
    "Fetched",
    "ItemKind",
    "ItemRef",
    "MediaLimits",
    "MediaRef",
    "MediaTransient",
    "MediaType",
    "RefKind",
    "Unavailable",
    "bare",
    "fetch_checked",
    "image_outcome",
    "sniff",
    "too_large",
]

MediaType = Literal["image/png", "image/jpeg", "image/gif", "image/webp"]
ItemKind = Literal["issue", "issue_comment", "review", "review_comment"]
#: `asset`: an upload GitHub hosts. `file`: a non-image upload, which GitHub renders as a link and
#: never signs. `external`: any other image an author embeds by URL, served through camo.
RefKind = Literal["asset", "file", "external"]

HTML_IMAGE: Final = re.compile(
    r"<img\b[^>]{0,1024}?\bsrc\s*=\s*[\"']([^\"'\s]{1,4096})[\"']", re.IGNORECASE
)

_MB: Final = 1024 * 1024

#: `Unavailable.reason`: what the prompt tells the agent about an image it does not get.
NOT_AN_IMAGE: Final = "not an image"
UNEXPECTED_REDIRECT: Final = "unexpected redirect"
_NOT_ACCESSIBLE: Final = "not accessible"
_MAX_REDIRECTS: Final = 5


def bare(url: str) -> str:
    """`url` without its query or fragment — the only form this module ever prints."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"


SIGNED_HOST: Final = "private-user-images.githubusercontent.com"
LEGACY_HOST: Final = "user-images.githubusercontent.com"
CAMO_HOST: Final = "camo.githubusercontent.com"


class _RedactSignedUrls(logging.Filter):
    """httpx logs every request URL at INFO, and a signed URL is a bearer credential."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._bare(arg) for arg in record.args)
        return True

    @staticmethod
    def _bare(arg: object) -> object:
        if isinstance(arg, httpx.URL | str):
            try:
                host = urlsplit(str(arg)).hostname
            except ValueError:
                return arg
            signed = "jwt=" in str(arg) or "token=" in str(arg)
            if host in (SIGNED_HOST, LEGACY_HOST, CAMO_HOST) or signed:
                return bare(str(arg))
        return arg


logging.getLogger("httpx").addFilter(_RedactSignedUrls())


@dataclass(frozen=True, slots=True)
class MediaRef:
    """One media link as written in text. `origin` carries no query string, so no signature."""

    kind: RefKind
    origin: str
    asset: str


@dataclass(frozen=True, slots=True)
class ItemRef:
    """One observed item: the issue itself (`id` None), or a comment, review or inline comment on
    issue or PR `key`. `on_ticket` says which side holds it: the tracker, or the code host (a
    pull request's text), which decides where its images are fetched."""

    kind: ItemKind
    key: str
    id: int | None = None
    on_ticket: bool = True


def sniff(content: bytes) -> MediaType | None:
    """The image type by magic bytes — authoritative over any Content-Type header."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


@dataclass(frozen=True, slots=True)
class Fetched:
    ref: MediaRef
    media_type: MediaType
    content: bytes = field(repr=False)
    sha256: str


@dataclass(frozen=True, slots=True)
class Unavailable:
    ref: MediaRef
    reason: str


class MediaTransient(Exception):
    """The code host or tracker could not serve an image right now.

    Not a `RuntimeError`, so the tick rolls back and the spawn is retried rather than escalated
    (`worker/failures.py`'s `_PERMANENT_CONFIG_ERRORS`). The message is built from `bare()` URLs
    only: after enough ticks it becomes a quarantine's recorded error.
    """


@dataclass(frozen=True, slots=True)
class MediaLimits:
    #: Above 20 images in one request the Anthropic API caps each at 2000 px.
    images: int = 20
    #: Under the direct API's 10 MB base64 limit. The claude CLI re-encodes a large image itself;
    #: codex does not, so this is what bounds its request.
    image_bytes: int = 5 * _MB
    #: The Anthropic API's 32 MB request cap, counted before base64 adds a third: the claude CLI
    #: re-encodes a large image, and OpenAI's cap is 512 MB. Also a bound on stdin and memory.
    run_bytes: int = 32 * _MB
    #: Download tries per image; each after the first re-signs from a fresh `body_html`.
    attempts: int = 3
    #: The whole resolution, well inside a ticket's lease (`settings.lease_seconds`).
    budget_seconds: float = 60.0


def too_large(ref: MediaRef, limits: MediaLimits) -> Unavailable:
    return Unavailable(ref, f"over the {limits.image_bytes // _MB} MB image limit")


def image_outcome(ref: MediaRef, content: bytes, limits: MediaLimits) -> Fetched | Unavailable:
    if len(content) > limits.image_bytes:
        return too_large(ref, limits)
    media_type = sniff(content)
    if media_type is None:
        return Unavailable(ref, NOT_AN_IMAGE)
    return Fetched(ref, media_type, content, hashlib.sha256(content).hexdigest())


async def fetch_checked(
    http: httpx.AsyncClient,
    ref: MediaRef,
    target: str,
    *,
    limits: MediaLimits,
    headers_for: Callable[[str], Mapping[str, str]],
    refused_transport: Callable[[BaseException], bool] | None = None,
) -> Fetched | Unavailable:
    """Download an image an author linked, checking every hop (`hosts.check_fetch_url`) before
    it connects. `headers_for` is asked again for each hop, so a credential meant for one host
    never follows a redirect to another; `refused_transport` names a transport error that means
    the host is not accessible rather than briefly down."""
    for _hop in range(_MAX_REDIRECTS + 1):
        try:
            await check_fetch_url(target)
        except HostRefused:
            return Unavailable(ref, _NOT_ACCESSIBLE)
        except HostLookupFailed as exc:
            raise MediaTransient(f"looking up {bare(target)} failed: {exc}") from None
        try:
            response = await http.get(target, headers=headers_for(target))
        except httpx.TransportError as exc:
            if refused_transport is not None and refused_transport(exc):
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
    return image_outcome(ref, response.content, limits)
