"""The login of the account that owns the deployment's GitHub App, for the webhook.

Read with the deployment's own key, so nothing a project stores decides it, and kept for the
process. The webhook asks for it only after a signature verifies, and a failed read is not tried
again for `RETRY_SECONDS`: a project's secret is its members' to sign with.
"""

from __future__ import annotations

import asyncio
import logging
import time
from functools import lru_cache
from typing import Protocol

from pydantic import SecretStr

from orchestrator.forge.host import github_host
from orchestrator.github.client import GitHubClient
from orchestrator.github.connection import GitHubConnection
from orchestrator.settings import GitHubAppSettings

__all__ = ["AppOwner", "DeploymentAppOwner", "deployment_app_owner"]

log = logging.getLogger(__name__)

READ_SECONDS = 5.0
RETRY_SECONDS = 60.0


class AppOwner(Protocol):
    @property
    def known(self) -> str | None: ...

    async def read(self) -> str | None: ...


class DeploymentAppOwner:
    def __init__(self, client: GitHubClient) -> None:
        self._client = client
        self._known: str | None = None
        self._failed_at: float | None = None
        self._lock = asyncio.Lock()

    @property
    def known(self) -> str | None:
        """Lower-cased; None until a read succeeds. Never a network call."""
        return self._known

    async def read(self) -> str | None:
        async with self._lock:
            waiting = (
                self._failed_at is not None
                and time.monotonic() - self._failed_at < RETRY_SECONDS
            )
            if self._known is None and not waiting:
                try:
                    async with asyncio.timeout(READ_SECONDS):
                        _app_id, self._known = await self._client.app_identity()
                except Exception:
                    log.exception("the deployment's GitHub App owner could not be read")
                if self._known is None:
                    self._failed_at = time.monotonic()
            return self._known


@lru_cache(maxsize=1)
def _owner(app_id: str, private_key: SecretStr) -> DeploymentAppOwner:
    return DeploymentAppOwner(
        GitHubClient(
            GitHubConnection(
                mode="factorial",
                app_id=app_id,
                private_key=private_key,
                token=None,
                webhook_secret=None,
                bot_login="",
                installations={},
                host=github_host(None),
            )
        )
    )


def deployment_app_owner(app: GitHubAppSettings) -> DeploymentAppOwner | None:
    return _owner(app.app_id, app.private_key) if app.configured else None
