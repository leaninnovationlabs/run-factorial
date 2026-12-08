"""Per-project GitLab credentials.

The UI stores these, for the server the project names: a settings write that moves it to another
address removes them (`forget_moved_server`). The global FACTORIAL_GITLAB__* token and webhook
secret are a fallback only for a project on the deployment's own GitLab host, and never under
multi-org.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.registry import project_forge
from orchestrator.client_pool import ClientPool, fingerprint, for_loop
from orchestrator.db.models import Project
from orchestrator.factorial.source import RepoConfigSource
from orchestrator.forge.hosts import (
    HostRefused,
    check_base_url,
    uses_deployment_credentials,
)
from orchestrator.gitlab.client import GitLabClient
from orchestrator.gitlab.contents import GitLabContents
from orchestrator.secrets import store
from orchestrator.settings import GitLabSettings, Settings, get_settings, normalized_origin

__all__ = [
    "SERVER_SECRETS",
    "TOKEN_SECRET",
    "WEBHOOK_SECRET_NAME",
    "client_for_project",
    "config_source_for",
    "forget_moved_server",
    "gitlab_bag",
    "settings_for_project",
    "webhook_secret_for",
]

log = logging.getLogger(__name__)

TOKEN_SECRET = "GITLAB_TOKEN"
WEBHOOK_SECRET_NAME = "GITLAB_WEBHOOK_SECRET"
CA_SECRET = "GITLAB_CA_BUNDLE"
#: Given for one server, and removed when the project moves to another.
SERVER_SECRETS = (CA_SECRET, TOKEN_SECRET, WEBHOOK_SECRET_NAME)


def gitlab_bag(project: Project) -> dict[str, Any]:
    settings = project.settings if isinstance(project.settings, dict) else {}
    bag = settings.get("gitlab")
    return bag if isinstance(bag, dict) else {}


def _server(settings: object) -> str:
    """The origin and path `settings_for_project` sends a project's own token to, whatever forge
    the project is on: the project's own, else the deployment's. Never equal for two that differ;
    one origin may serve different applications by path."""
    bag = settings.get("gitlab") if isinstance(settings, dict) else None
    raw = str(bag.get("base_url") or "").strip() if isinstance(bag, dict) else ""
    raw = raw or get_settings().gitlab.base_url.strip()
    origin = normalized_origin(raw)
    return f"{origin}{urlsplit(raw).path.rstrip('/')}" if origin else raw


async def forget_moved_server(
    session: AsyncSession, project: Project, before: object, *, left: bool
) -> list[str]:
    """Remove the secrets given for a project's GitLab server when its settings, `before` this
    write, named another, or the project `left` GitLab, whose runs alone are refused them by name.
    Return the names removed. In the write's own transaction, so no
    reader finds the new server beside the old token. Any move counts, from no server too: a
    token stored before one was named was given for none."""
    if not left and _server(before) == _server(project.settings):
        return []
    removed = [name for name in SERVER_SECRETS if await store.delete(session, project.id, name)]
    if removed:
        log.info("project %s moved its GitLab server; removed %s", project.id, removed)
    return removed


def _ca_path(raw: str) -> Path | None:
    """`~` expands from the environment alone; nothing here touches the disk."""
    return Path(raw).expanduser() if raw else None


def _deployment_credentials(base: str, settings: Settings) -> bool:
    return uses_deployment_credentials(
        base, operator_base=settings.gitlab.base_url, multi_org=settings.multi_org.enabled
    )


def _pasted_pem(raw: object) -> str:
    text = str(raw or "").strip()
    return text if text.startswith("-----BEGIN") else ""


async def webhook_secret_for(session: AsyncSession, project: Project) -> str:
    """The project's own GitLab webhook secret, or the deployment's where it may use it."""
    row = await store.get(session, project.id, WEBHOOK_SECRET_NAME)
    if row is not None and row.get_secret_value():
        return row.get_secret_value()
    settings = get_settings()
    base = str(gitlab_bag(project).get("base_url") or settings.gitlab.base_url or "").strip()
    if _deployment_credentials(base, settings):
        return settings.gitlab.webhook_secret.get_secret_value()
    return ""


async def settings_for_project(
    session: AsyncSession, project: Project, *, deployment_token: bool = True
) -> GitLabSettings | None:
    """None when the project has no GitLab URL or token, or names a host it may not (`hosts`);
    `HostLookupFailed` when that host's lookup did not answer. None too when the project moved to
    another server since `project` was read: its secrets may be the new server's. The deployment's
    token serves only a project on the deployment's own host, and none at all under multi-org or
    without `deployment_token`. The webhook secret is not filled in: only `webhook_secret_for`
    reads it."""
    bag = gitlab_bag(project)
    server = _server(project.settings)
    settings = get_settings()
    operator = settings.gitlab
    own_base = str(bag.get("base_url") or "").strip()
    base = own_base or operator.base_url.strip()
    if not base:
        return None
    if own_base:
        try:
            await check_base_url(
                own_base, operator_base=operator.base_url, multi_org=settings.multi_org.enabled
            )
        except HostRefused as exc:
            log.warning("project %s names a GitLab host it may not use: %s", project.id, exc)
            return None
    found = {
        name: value.get_secret_value()
        for name, value in (
            await store.get_many(session, project.id, (TOKEN_SECRET, CA_SECRET))
        ).items()
    }
    # After the secrets, so a move committed before they were read shows here.
    now = await session.scalar(select(Project.settings).where(Project.id == project.id))
    if _server(now) != server:
        log.info("project %s moved its GitLab server while its settings were read", project.id)
        return None
    token = found.get(TOKEN_SECRET) or (
        operator.token.get_secret_value()
        if deployment_token and _deployment_credentials(base, settings)
        else ""
    )
    if not token:
        return None
    pem = (
        found.get(CA_SECRET)
        or str(bag.get("ca_pem") or "")
        or _pasted_pem(bag.get("ca_bundle"))
        or _pasted_pem(operator.ca_bundle)
    )
    ca_path = "" if _pasted_pem(operator.ca_bundle) else str(operator.ca_bundle or "").strip()
    own_ca = str(bag.get("ca_bundle") or "").strip()
    # Under multi-org a project's path is never read (`hosts.check_project_gitlab`).
    if own_ca and not _pasted_pem(own_ca) and not settings.multi_org.enabled:
        ca_path = own_ca
    return GitLabSettings(
        base_url=base,
        token=SecretStr(token),
        ca_bundle=_ca_path(ca_path),
        ca_pem=pem,
        bot_login=str(bag.get("bot_login") or operator.bot_login or ""),
    )


def _fingerprint(settings: GitLabSettings) -> str:
    return fingerprint(
        settings.base_url,
        settings.token.get_secret_value(),
        str(settings.ca_bundle or ""),
        settings.ca_pem or "",
        settings.bot_login,
    )


def _new_pool() -> ClientPool[GitLabSettings, GitLabClient]:
    return ClientPool(GitLabClient, _fingerprint)


_pools: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, ClientPool[GitLabSettings, GitLabClient]
] = weakref.WeakKeyDictionary()


def _pool() -> ClientPool[GitLabSettings, GitLabClient]:
    return for_loop(_pools, _new_pool)


async def client_for_project(session: AsyncSession, project: Project) -> GitLabClient | None:
    resolved = await settings_for_project(session, project)
    if resolved is None:
        await _pool().forget(project.id)
        return None
    return await _pool().client(project.id, resolved)


async def config_source_for(
    session: AsyncSession,
    project: Project,
    *,
    github: RepoConfigSource | None,
    gitlab: Callable[[Project], Awaitable[GitLabClient | None]] | None = None,
) -> RepoConfigSource | None:
    """The reader for `.factorial/` on this project.

    A GitLab forge never falls back to GitHub: that would make process sync demand a GitHub
    connection for a project whose code lives on GitLab. The forge is the Git source's host,
    so it holds before any ticket source exists.
    `None` means the chosen forge is not configured: GitLab has no URL or `GITLAB_TOKEN`,
    or this is a GitHub forge and `github` itself is None. `gitlab` stands in for
    `client_for_project` where the caller may not open the stored token.
    """
    if await project_forge(session, project) == "gitlab":
        resolve = gitlab or partial(client_for_project, session)
        client = await resolve(project)
        if client is None:
            return None
        return RepoConfigSource(GitLabContents(client))
    return github
