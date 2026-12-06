"""Jira Data Center's webhook, signed with the stored `JIRA_WEBHOOK_SECRET`.

A Jira administrator registers it under Administration > System > Advanced > WebHooks, with the
project's tracker webhook URL, the JQL filter `project = <KEY>`, that secret, and the events
issue created, updated and deleted. Those suffice: a new comment also fires `jira:issue_updated`,
and Jira does not apply the JQL filter to comment events (its known issue JRA-59980). The reader
still accepts the three comment events, so a webhook registered for every event works too.

Jira signs a delivery `X-Hub-Signature: sha256=<hex>`, an HMAC-SHA256 of the raw body under the
secret. A verified delivery is a wake only: it names the issue it is about, when it carries one,
and only an issue created or updated can make one admissible; the poll it wakes says what
changed. The audit row gets the event's name, never a summary, a description or a comment's text.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from typing import Any, Final

from orchestrator.adapters.webhooks import TrackerWake

__all__ = ["SIGNATURE_HEADER", "JiraWebhook"]

SIGNATURE_HEADER: Final = "X-Hub-Signature"
_EVENTS: Final = frozenset(
    {
        "jira:issue_created",
        "jira:issue_updated",
        "jira:issue_deleted",
        "comment_created",
        "comment_updated",
        "comment_deleted",
    }
)
_ADMITTING: Final = frozenset({"jira:issue_created", "jira:issue_updated"})
_NOTHING: Final = TrackerWake(key=None, may_admit=False, facts={})


class JiraWebhook:
    def verify(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        given = headers.get(SIGNATURE_HEADER)
        if not isinstance(given, str) or not secret:
            return False
        method, _, digest = given.partition("=")
        if method != "sha256":
            return False
        try:
            claimed = bytes.fromhex(digest)
        except ValueError:
            return False
        expected = hmac.new(secret.encode(), body, hashlib.sha256).digest()
        return hmac.compare_digest(claimed, expected)

    def read(self, headers: Mapping[str, str], body: bytes) -> TrackerWake:
        del headers
        try:
            payload: Any = json.loads(body)
        except (ValueError, RecursionError):
            return _NOTHING
        if not isinstance(payload, dict):
            return _NOTHING
        event = payload.get("webhookEvent")
        if not isinstance(event, str) or event not in _EVENTS:
            return _NOTHING
        issue = payload.get("issue")
        key = issue.get("key") if isinstance(issue, dict) else None
        return TrackerWake(
            key=key if isinstance(key, str) else None,
            may_admit=event in _ADMITTING,
            facts={"jira_event": event},
        )
