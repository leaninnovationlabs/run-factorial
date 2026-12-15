"""Where a project's forge answers: one object every client, link and run reads its host from.

GitHub has no deployment-wide host: an empty `settings.github.base_url` is github.com, and any
other origin is a GitHub Enterprise Server, whose REST API is `/api/v3` and GraphQL
`/api/graphql`. GitLab keeps its project base URL, then the operator's, under `api_prefix`.
`ca_pem` is the PEM the project's settings carry; the GitLab CA stored as a project secret is
added by `gitlab.project_client`, which reads the store.
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from orchestrator.settings import get_settings, normalized_origin

# `orchestrator.adapters` is imported where it is used: it imports the GitHub client, which imports
# this module, and the settings import that chain while they load.
if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.adapters.display import HostDisplay

__all__ = [
    "GITHUB_ORIGIN",
    "ForgeHost",
    "ForgeKind",
    "forge_host",
    "forge_host_for_settings",
    "github_host",
    "github_origin",
    "ssl_context_for",
    "ssl_context_with_deployment_ca",
    "tls_verify",
]

log = logging.getLogger(__name__)

type ForgeKind = Literal["github", "gitlab"]

GITHUB_ORIGIN = "https://github.com"
_GITHUB_API = "https://api.github.com"
_GITLAB_ORIGIN = "https://gitlab.com"


@dataclass(frozen=True, slots=True)
class ForgeHost:
    kind: ForgeKind
    web_origin: str
    api_url: str
    graphql_url: str | None
    ca_pem: str | None

    @property
    def git_host(self) -> str:
        return urlsplit(self.web_origin).netloc

    def display(self) -> HostDisplay:
        from orchestrator.adapters.display import display_for

        return display_for(self.kind, origin=self.web_origin)


def _bag(settings: Mapping[str, object] | None, key: str) -> Mapping[str, object]:
    bag = (settings or {}).get(key)
    return bag if isinstance(bag, Mapping) else {}


def _text(bag: Mapping[str, object], key: str) -> str:
    raw = bag.get(key)
    return raw.strip() if isinstance(raw, str) else ""


def _pem(*candidates: object) -> str | None:
    for raw in candidates:
        text = str(raw or "").strip()
        if text.startswith("-----BEGIN"):
            return text
    return None


def github_origin(url: str) -> str:
    """`url` as the origin a GitHub server is stored and compared by: lower-cased, with no
    slash and no default port. Empty for an empty or unreadable URL."""
    normal = normalized_origin(url) if url.strip() else None
    if normal is None:
        return ""
    for default in (":443", ":80"):
        scheme = "https" if default == ":443" else "http"
        if normal.startswith(f"{scheme}://") and normal.endswith(default):
            return normal.removesuffix(default)
    return normal


def _github(settings: Mapping[str, object] | None) -> ForgeHost:
    bag = _bag(settings, "github")
    origin = github_origin(_text(bag, "base_url"))
    ca = _pem(bag.get("ca_bundle"))
    if not origin or origin == GITHUB_ORIGIN:
        return ForgeHost("github", GITHUB_ORIGIN, _GITHUB_API, f"{_GITHUB_API}/graphql", ca)
    return ForgeHost("github", origin, f"{origin}/api/v3", f"{origin}/api/graphql", ca)


def github_host(settings: object) -> ForgeHost:
    """The GitHub host `settings` name, whatever forge the project is on now."""
    return _github(settings if isinstance(settings, Mapping) else None)


def tls_verify(host: ForgeHost) -> ssl.SSLContext | bool:
    """System CAs plus the host's pasted PEM. Not for GitLab, whose CA also comes from a
    project secret and the operator's file (`gitlab.client.tls_verify`)."""
    return ssl_context_for(host.ca_pem or "")


def ssl_context_for(pem: str, cafile: Path | None = None) -> ssl.SSLContext | bool:
    """System CAs plus `pem` and `cafile`; True when there is neither."""
    if not pem and cafile is None:
        return True
    ctx = ssl.create_default_context()
    if pem:
        ctx.load_verify_locations(cadata=pem)
    if cafile is not None:
        ctx.load_verify_locations(cafile=str(cafile.expanduser()))
    return ctx


def ssl_context_with_deployment_ca(pem: str) -> ssl.SSLContext | bool:
    """`ssl_context_for(pem)` plus the operator's extra CAs. `FACTORIAL_GITLAB__CA_BUNDLE` is the
    one place an operator names a private PKI, and that PKI signs more than GitLab. A bundle that
    does not load is logged and left out: a server a public authority signed needs none of it."""
    operator = get_settings().gitlab
    path = None if _pem(operator.ca_bundle) else operator.ca_bundle
    inline = _pem(operator.ca_pem, operator.ca_bundle) or ""
    try:
        return ssl_context_for(f"{pem}\n{inline}".strip(), path)
    except OSError as exc:  # ssl.SSLError is one
        log.warning("the deployment's CA bundle could not be loaded: %s", exc)
        return ssl_context_for(pem)


def _gitlab(settings: Mapping[str, object] | None) -> ForgeHost:
    bag = _bag(settings, "gitlab")
    operator = get_settings().gitlab
    origin = (_text(bag, "base_url") or operator.base_url.strip() or _GITLAB_ORIGIN).rstrip("/")
    own = normalized_origin(operator.base_url) if operator.base_url.strip() else None
    operator_ca = (
        (operator.ca_pem, operator.ca_bundle)
        if own is not None and normalized_origin(origin) == own
        else ()
    )
    ca = _pem(bag.get("ca_pem"), bag.get("ca_bundle"), *operator_ca)
    return ForgeHost(
        "gitlab", origin, f"{origin}{operator.api_prefix}", f"{origin}/api/graphql", ca
    )


def forge_host_for_settings(tracker_kind: str | None, settings: object) -> ForgeHost:
    """`forge_host` for a caller holding the settings without the project row. Only the
    project's own forge's bag is read: a switch of host leaves the other in place."""
    from orchestrator.adapters.split import forge_kind_of

    bag = settings if isinstance(settings, Mapping) else None
    if forge_kind_of(tracker_kind, bag) == "gitlab":
        return _gitlab(bag)
    return _github(bag)


def forge_host(project: object, tracker_kind: str | None = None) -> ForgeHost:
    """The project's forge host, from its stored settings alone: no lookup, no check. A writer
    runs `forge.hosts.check_project_*` on the way in and a client builder `check_base_url`
    before it connects."""
    return forge_host_for_settings(tracker_kind, getattr(project, "settings", None))
