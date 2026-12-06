"""Jira Data Center's webhook: a delivery signed `X-Hub-Signature: sha256=<hex>` over its raw body
is a wake for the issue it names, and nothing it carries but its event name reaches the audit
row."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from typing import Any

import pytest

from orchestrator.adapters.webhooks import TrackerWake
from orchestrator.events.writer import (
    _is_secretish,  # pyright: ignore[reportPrivateUsage]
)
from orchestrator.jira.webhook import SIGNATURE_HEADER, JiraWebhook

_SECRET = "webhook-secret"


def _delivery(payload: Mapping[str, Any], secret: str = _SECRET) -> tuple[dict[str, str], bytes]:
    body = json.dumps(payload).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {SIGNATURE_HEADER: f"sha256={digest}"}, body


def _event(event: str, key: object = "ABC-1") -> dict[str, Any]:
    return {
        "webhookEvent": event,
        "timestamp": 1767261600000,
        "issue": {"id": "10001", "key": key, "fields": {"summary": "Sign in"}},
    }


def test_a_signed_delivery_verifies() -> None:
    headers, body = _delivery(_event("jira:issue_created"))

    assert JiraWebhook().verify(headers, body, _SECRET) is True


def test_forgeries_do_not_verify() -> None:
    webhook = JiraWebhook()
    headers, body = _delivery(_event("jira:issue_created"))
    other, _ = _delivery(_event("jira:issue_created"), "another")
    sha1 = hmac.new(_SECRET.encode(), body, hashlib.sha1).hexdigest()
    forged: list[Mapping[str, str]] = [
        {},
        other,
        {SIGNATURE_HEADER: "garbled"},
        {SIGNATURE_HEADER: "sha256=" + "é" * 64},
        {SIGNATURE_HEADER: "☃"},
        {SIGNATURE_HEADER: f"sha1={sha1}"},
        {SIGNATURE_HEADER: headers[SIGNATURE_HEADER].removeprefix("sha256=")},
        {SIGNATURE_HEADER: "sha256="},
        {SIGNATURE_HEADER: headers[SIGNATURE_HEADER].replace("sha256=", "sha512=")},
    ]
    keyless, _ = _delivery(_event("jira:issue_created"), "")

    assert [given for given in forged if webhook.verify(given, body, _SECRET) is not False] == []
    assert webhook.verify(headers, body + b" ", _SECRET) is False
    assert webhook.verify(headers, body, "") is False
    assert webhook.verify(keyless, body, "") is False


@pytest.mark.parametrize("event", ["jira:issue_created", "jira:issue_updated"])
def test_read_names_the_issue_and_admits_on_create_and_update(event: str) -> None:
    headers, body = _delivery(_event(event))

    wake = JiraWebhook().read(headers, body)

    assert wake == TrackerWake(key="ABC-1", may_admit=True, facts={"jira_event": event})


def test_an_issue_event_names_its_key() -> None:
    headers, body = _delivery(_event("jira:issue_deleted", key="AB_C-12"))

    wake = JiraWebhook().read(headers, body)

    assert wake == TrackerWake(
        key="AB_C-12", may_admit=False, facts={"jira_event": "jira:issue_deleted"}
    )


@pytest.mark.parametrize("event", ["comment_created", "comment_updated", "comment_deleted"])
def test_a_comment_event_wakes_without_admitting(event: str) -> None:
    payload = {**_event(event), "comment": {"id": "10100", "body": "Looks good."}}
    headers, body = _delivery(payload)

    wake = JiraWebhook().read(headers, body)

    assert wake == TrackerWake(key="ABC-1", may_admit=False, facts={"jira_event": event})


def test_a_comment_event_without_an_issue_wakes_the_project() -> None:
    """Data Center's comment events may carry no `issue`: the wake is for the project, whose
    poll finds the comment."""
    payload = {
        "webhookEvent": "comment_created",
        "comment": {"id": "10100", "body": "Looks good.", "author": {"name": "alice"}},
    }
    headers, body = _delivery(payload)

    wake = JiraWebhook().read(headers, body)

    assert wake == TrackerWake(key=None, may_admit=False, facts={"jira_event": "comment_created"})


def test_facts_carry_no_text() -> None:
    payload = {
        **_event("comment_created"),
        "comment": {"id": "10100", "body": "Please also handle the admin page."},
    }
    payload["issue"]["fields"]["description"] = "A long description a person wrote."
    headers, body = _delivery(payload)
    headers["X-Atlassian-Webhook-Retry"] = "2"

    wake = JiraWebhook().read(headers, body)

    assert wake.facts == {"jira_event": "comment_created"}
    assert not any(_is_secretish(name) for name in wake.facts)


def test_a_key_that_is_not_text_names_nothing() -> None:
    headers, body = _delivery(_event("jira:issue_updated", key=12))

    assert JiraWebhook().read(headers, body).key is None


@pytest.mark.parametrize(
    "junk",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[" * 100_000,
        b"[]",
        b"null",
        b"{}",
        json.dumps(_event("worklog_created")).encode(),
        json.dumps({"webhookEvent": ["jira:issue_created"]}).encode(),
    ],
    ids=["empty", "text", "not-utf8", "deep", "list", "null", "object", "worklog", "event-list"],
)
def test_junk_names_nothing(junk: bytes) -> None:
    headers, _ = _delivery(_event("jira:issue_created"))

    assert JiraWebhook().read(headers, junk) == TrackerWake(key=None, may_admit=False, facts={})
