"""Jira Data Center's connection: what a project keeps in `project.settings["jira"]`, how it is
asked of Jira before it is stored, and the client built from it.

A person gives the address they open Jira at, with its context path if it has one, and the PEM of
a private certificate authority when one signed Jira's certificate. The personal access token and
the webhook secret are secrets, stored apart (`JIRA_ACCESS_TOKEN`, `JIRA_WEBHOOK_SECRET`).
Connecting asks `/serverInfo` whether the site is Data Center, and `/myself` which user the token
belongs to, and keeps that username: that user writes for Factorial, and its comments are
Factorial's own.
"""

from __future__ import annotations

import logging
import re
import ssl
from collections.abc import Mapping
from typing import Final

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.connection import ConnectionRefused, SettingField, TrackerSettings
from orchestrator.db.models import Project
from orchestrator.forge.hosts import (
    MAX_CA_CHARS,
    HostLookupFailed,
    HostRefused,
    check_base_url,
    checked_base_url,
)
from orchestrator.jira.client import (
    JIRA_ACCESS_TOKEN,
    UNTRUSTED,
    JiraClient,
    JiraError,
    JiraSettings,
    forget_client,
    pooled_client,
)
from orchestrator.secrets import store

__all__ = ["JIRA_SETTINGS", "USERNAME", "check_jira_bag", "connect_jira", "jira_connection"]

log = logging.getLogger(__name__)

#: A Jira Data Center username, as `/myself` gives one; it must also be printable. A username is
#: written into JQL and wiki markup, so a quote, a backslash or a control character is refused.
USERNAME: Final = re.compile(r'[^\x00-\x1f\x7f"\\]{1,255}')
_TEXT_CHARS: Final = 100
_REFUSED_TOKEN: Final = "Jira refused the personal access token."

_FIELDS: Final = (
    SettingField(
        "base_url",
        "Base URL",
        "url",
        True,
        "The address you open Jira at, with its path if it has one, such as "
        "https://jira.example.com or https://example.com/jira.",
    ),
    SettingField(
        "issue_type",
        "Issue type for new issues",
        "text",
        False,
        "The issue type of an issue Factorial opens, such as Task or Story.",
        default="Task",
    ),
    SettingField(
        "close_transition",
        "Close transition",
        "text",
        False,
        "The transition that closes an issue; leave it empty to use one that leads to a done "
        "status.",
    ),
    SettingField(
        "ca_pem",
        "Certificate authority",
        "pem",
        False,
        "The PEM certificate of the private authority that signed Jira's HTTPS certificate. "
        "Leave it empty when a public authority signed it, or one this deployment already trusts.",
    ),
)


def check_jira_bag(bag: object) -> dict[str, object]:
    """The bag as it is stored, or `ValueError` saying why it cannot be. No network. Only the
    fields of the form, and the username connecting found, are kept."""
    if not isinstance(bag, dict):
        raise ValueError("Jira's settings need a base URL.")
    kept: dict[str, object] = {"base_url": _base_url(bag.get("base_url"))}
    for name in ("issue_type", "close_transition"):
        text = _text(name, bag.get(name))
        if text:
            kept[name] = text
    ca = _ca(bag.get("ca_pem"))
    if ca:
        kept["ca_pem"] = ca
    account = bag.get("account")
    if account is not None:
        if not _is_username(account):
            raise ValueError("The Jira connection's account is not a username Jira gives.")
        kept["account"] = account
    return kept


async def connect_jira(
    bag: Mapping[str, object], credentials: Mapping[str, SecretStr]
) -> dict[str, object]:
    """`bag`, checked by `check_jira_bag`, with the username the token belongs to.
    `ConnectionRefused` when Jira refuses the token, is a Cloud site, names no user or presents a
    certificate the connection does not trust; `JiraError` when Jira does not answer."""
    base = str(bag["base_url"])
    try:
        await check_base_url(base, operator_base="")
    except HostRefused as exc:
        raise ConnectionRefused(str(exc)) from None
    except HostLookupFailed:
        raise JiraError(None, "the Jira site's name could not be looked up") from None
    token = credentials.get(JIRA_ACCESS_TOKEN)
    if token is None or not token.get_secret_value().strip():
        raise ConnectionRefused("The Jira connection needs a personal access token.")
    ca = bag.get("ca_pem")
    client = JiraClient(
        JiraSettings(
            base_url=base, token=token, account="", ca_pem=ca if isinstance(ca, str) else ""
        )
    )
    try:
        info = await client.get("/rest/api/2/serverInfo")
        if isinstance(info, dict) and info.get("deploymentType") == "Cloud":
            raise ConnectionRefused(
                "This is a Jira Cloud site. Factorial connects to Jira Data Center."
            )
        me = await client.get("/rest/api/2/myself")
    except JiraError as exc:
        if exc.status in {401, 403}:
            raise ConnectionRefused(_REFUSED_TOKEN) from None
        if exc.status == 404:
            raise ConnectionRefused(f"No Jira Data Center answers at {base}.") from None
        if exc.status is None and exc.reason == UNTRUSTED:
            raise ConnectionRefused(
                f"{UNTRUSTED}. Paste the certificate authority that signed it."
            ) from None
        raise
    finally:
        await client.aclose()
    account = me.get("name") if isinstance(me, dict) else None
    if not _is_username(account):
        raise ConnectionRefused("Jira did not say which user the token belongs to.")
    connected = {name: value for name, value in bag.items() if name != "account"}
    connected["account"] = account
    return connected


async def jira_connection(session: AsyncSession, project: Project) -> JiraClient | None:
    """The project's Jira client; None without its base URL, its username or its personal access
    token, or for an address it may not name. `HostLookupFailed` when the address's lookup did
    not answer. Building one asks Jira nothing."""
    settings = await _settings(session, project)
    if settings is None:
        await forget_client(project.id)
        return None
    return await pooled_client(project.id, settings)


JIRA_SETTINGS: Final = TrackerSettings(
    key="jira", fields=_FIELDS, check=check_jira_bag, connect=connect_jira
)


async def _settings(session: AsyncSession, project: Project) -> JiraSettings | None:
    try:
        bag = check_jira_bag((project.settings or {}).get("jira"))
    except ValueError:
        return None
    account = bag.get("account")
    if not isinstance(account, str):
        return None
    token = (await store.get_many(session, project.id, (JIRA_ACCESS_TOKEN,))).get(
        JIRA_ACCESS_TOKEN
    )
    if token is None or not token.get_secret_value().strip():
        return None
    base = str(bag["base_url"])
    try:
        await check_base_url(base, operator_base="")
    except HostRefused as exc:
        log.warning("project %s names a Jira address it may not use: %s", project.id, exc)
        return None
    issue_type, close_transition, ca = (
        bag.get("issue_type"),
        bag.get("close_transition"),
        bag.get("ca_pem"),
    )
    return JiraSettings(
        base_url=base,
        token=token,
        account=account,
        issue_type=issue_type if isinstance(issue_type, str) else "Task",
        close_transition=close_transition if isinstance(close_transition, str) else None,
        ca_pem=ca if isinstance(ca, str) else "",
    )


def _is_username(value: object) -> bool:
    return isinstance(value, str) and USERNAME.fullmatch(value) is not None and value.isprintable()


def _base_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            "The Jira connection needs the address you open Jira at, such as "
            "https://jira.example.com."
        )
    try:
        url = checked_base_url(value, operator_base="")
    except HostRefused as exc:
        raise ValueError(str(exc)) from None
    return url.rstrip("/")


def _text(name: str, value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"The Jira connection's {name} is text.")
    text = value.strip()
    if len(text) > _TEXT_CHARS:
        raise ValueError(f"The Jira connection's {name} holds at most {_TEXT_CHARS} characters.")
    if not text.isprintable():
        raise ValueError(f"The Jira connection's {name} is one line of text.")
    return text


def _ca(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("The Jira connection's certificate authority is PEM text.")
    if len(value) > MAX_CA_CHARS:
        raise ValueError("The Jira connection's certificate authority is too long.")
    pem = value.strip()
    if not pem:
        return ""
    try:
        ssl.create_default_context().load_verify_locations(cadata=pem)
    except (ssl.SSLError, TypeError, ValueError) as exc:
        raise ValueError(
            "The Jira connection's certificate authority is not a readable PEM certificate."
        ) from exc
    return pem
