"""Trackers and code hosts register themselves, and an unknown kind is an error, never GitHub."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from orchestrator.adapters.display import display_for
from orchestrator.adapters.keys import NUMERIC_KEYS
from orchestrator.adapters.labels import LabelRule
from orchestrator.adapters.registry import (
    HostFailure,
    TrackerEntry,
    UnknownHost,
    host_failure,
    is_code_host,
    key_grammar,
    register_tracker,
    registered_forges,
    registered_trackers,
    shown_tracker,
    tracker_entry,
)
from orchestrator.adapters.split import forge_kind_of
from orchestrator.jira.client import JIRA_ACCESS_TOKEN, JIRA_WEBHOOK_SECRET, JiraError
from orchestrator.jira.connection import JIRA_SETTINGS
from orchestrator.jira.keys import JIRA_KEYS, normalize_project_key
from tests.jira_fake import JIRA_BASE
from tests.tracker_entries import SilentWebhook, registered


class _Teapot(Exception):
    pass


def _teapot(failure: object = None) -> TrackerEntry:
    return TrackerEntry(
        kind="teapot",
        name="Teapot",
        keys=NUMERIC_KEYS,
        code_host=False,
        connection="teapot",
        build=lambda _c: None,  # type: ignore[arg-type,return-value]
        failure=failure or (lambda _exc: None),  # type: ignore[arg-type]
    )


def test_the_shipped_hosts_register_themselves() -> None:
    assert {"github", "gitlab"} <= set(registered_trackers()) & set(registered_forges())
    assert is_code_host("github") and is_code_host("gitlab")
    assert not is_code_host("nosuch") and not is_code_host("nonesuch")
    assert key_grammar("gitlab") is NUMERIC_KEYS


def test_a_shipped_tracker_says_it_hosts_code() -> None:
    for kind in ("github", "gitlab"):
        entry = tracker_entry(kind)
        assert entry.code_host and entry.connection == kind
        assert registered_forges()[kind].connection == kind


def test_a_label_rule_says_why_it_refuses() -> None:
    rule = LabelRule(max_chars=20, forbidden=frozenset(" "))
    assert rule.refuses("factorial:build") is None
    assert rule.refuses("factorial:spec review") == "contains ' '"
    assert rule.refuses("factorial:" + "x" * 11) == "longer than 20 characters"


def test_a_tracker_states_its_label_limit_and_credentials_once() -> None:
    """The port reads them off its registration, so the two cannot disagree. A registration that
    says nothing gets the strictest shipped limit and no credentials."""
    for kind, chars in (("github", 50), ("gitlab", 255)):
        entry = tracker_entry(kind)
        port = entry.build(cast("Any", None))
        assert entry.labels == LabelRule(max_chars=chars)
        assert port.label_rule is entry.labels
        assert port.withheld_secrets is entry.credentials == frozenset()
    assert (_teapot().labels, _teapot().credentials) == (LabelRule(max_chars=50), frozenset())


@pytest.mark.parametrize(
    ("webhook", "credential", "says"),
    [
        (True, None, "names a webhook credential exactly when it has a webhook"),
        (False, "TEAPOT_HOOK", "names a webhook credential exactly when it has a webhook"),
        (True, "TEAPOT_ELSEWHERE", "TEAPOT_ELSEWHERE is not one of its credentials"),
    ],
    ids=["webhook-without", "credential-without", "outside-credentials"],
)
def test_a_trackers_webhook_verifies_with_one_of_its_credentials(
    webhook: bool, credential: str | None, says: str
) -> None:
    """A webhook secret outside the tracker's credentials would be an ordinary project secret,
    written on the Secrets page and given to any run that declares it, which could then sign a
    delivery itself."""
    with pytest.raises(ValueError, match=says):
        replace(
            _teapot(),
            credentials=frozenset({"TEAPOT_TOKEN", "TEAPOT_HOOK"}),
            webhook=SilentWebhook() if webhook else None,
            webhook_credential=credential,
        )
    hooked = replace(
        _teapot(),
        credentials=frozenset({"TEAPOT_TOKEN", "TEAPOT_HOOK"}),
        webhook=SilentWebhook(),
        webhook_credential="TEAPOT_HOOK",
    )
    assert (hooked.webhook_credential, _teapot().webhook_credential) == ("TEAPOT_HOOK", None)


def test_a_tracker_that_states_no_reference_form_takes_any_text_but_none() -> None:
    assert _teapot().normalize_ref("  acme/app ") == "acme/app"
    with pytest.raises(ValueError, match="needs a reference"):
        _teapot().normalize_ref("   ")


async def test_a_shipped_tracker_creates_a_label_where_it_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator.github import host as github_host
    from orchestrator.gitlab import host as gitlab_host

    made: list[tuple[object, ...]] = []

    async def record(*args: object) -> None:
        made.append(args)

    monkeypatch.setattr(github_host, "create_repo_label", record)
    monkeypatch.setattr(gitlab_host, "create_repo_label", record)
    github = github_host.GitHubTracker(cast("Any", SimpleNamespace(client="github-client")))
    gitlab = gitlab_host.GitLabTracker(cast("Any", "gitlab-client"))

    await github.create_label("acme/issues", "factorial:plan", "1d76db", "Plan")
    await gitlab.create_label("grp/issues", "factorial:plan", "1d76db", "Plan")

    assert made == [
        ("github-client", "acme/issues", "factorial:plan", "1d76db", "Plan"),
        ("gitlab-client", "grp/issues", "factorial:plan", "1d76db", "Plan"),
    ]


async def test_a_code_host_leaves_its_connection_to_the_access_rows() -> None:
    for kind in ("github", "gitlab"):
        found = await tracker_entry(kind).build(cast("Any", None)).check("acme/app")
        assert found.state == "ok"


def test_jira_is_an_installed_tracker_that_hosts_no_code() -> None:
    entry = tracker_entry("jira")

    assert (entry.name, entry.connection, entry.max_assignees) == ("Jira", "jira", 1)
    assert not is_code_host("jira") and "jira" not in registered_forges()
    assert key_grammar("jira") is JIRA_KEYS
    assert entry.labels == LabelRule(255, frozenset(" "), defined_on_use=True)
    assert entry.credentials == {JIRA_ACCESS_TOKEN, JIRA_WEBHOOK_SECRET}
    assert entry.webhook_credential == JIRA_WEBHOOK_SECRET
    assert entry.normalize_ref is normalize_project_key and entry.settings is JIRA_SETTINGS
    assert (entry.ref_label, entry.ref_example) == ("Jira project key", "ABC")
    assert host_failure(JiraError(429, "Rate limited.")) == HostFailure(429, "Rate limited.")


def test_a_jira_project_links_its_address_once_one_is_set() -> None:
    bag = {"base_url": "https://acme.example/jira"}

    shown = shown_tracker("jira", "ABC", {"jira": bag})

    assert shown_tracker("jira", "ABC", {}) is None
    assert shown_tracker("jira", "ABC", {"jira": {"base_url": "https://127.0.0.1"}}) is None
    assert shown is not None
    assert (shown.name, shown.ticket_noun) == ("Jira", "issue")
    assert shown.ticket_href("ABC-1") == "https://acme.example/jira/browse/ABC-1"
    assert shown.new_ticket_url == "https://acme.example/jira/secure/CreateIssue!default.jspa"
    assert shown_tracker("jira", "ABC", {"jira": {"base_url": JIRA_BASE}}) is not None


def test_an_unknown_kind_is_an_error_never_github() -> None:
    with pytest.raises(UnknownHost, match="no tracker named nosuch is installed"):
        tracker_entry("nosuch")
    with pytest.raises(UnknownHost):
        key_grammar("nosuch")
    with pytest.raises(UnknownHost):
        display_for("nosuch")
    assert display_for(None).kind == "github"


def test_a_code_host_is_displayed_as_it_registered() -> None:
    for kind, entry in registered_forges().items():
        assert display_for(kind) is entry.display


def test_a_tracker_that_hosts_no_code_is_no_code_host() -> None:
    with registered(_teapot()):
        assert key_grammar("teapot") is NUMERIC_KEYS
        assert not is_code_host("teapot")
        assert forge_kind_of("teapot") is None
        assert forge_kind_of("teapot", {"forge": "gitlab"}) == "gitlab"


def test_a_registered_host_classifies_its_own_failures() -> None:
    def failure(exc: BaseException) -> HostFailure | None:
        return HostFailure(418) if isinstance(exc, _Teapot) else None

    with registered(_teapot(failure)):
        assert host_failure(_Teapot()) == HostFailure(418)
        assert host_failure(ValueError()) is None
    assert "teapot" not in registered_trackers()


def test_the_shipped_hosts_classify_their_http_errors() -> None:
    import httpx
    from githubkit.exception import RequestFailed
    from githubkit.response import Response

    from orchestrator.gitlab.client import GitLabError

    request = httpx.Request("GET", "https://api.github.com/repos/acme/app")
    github = RequestFailed(Response(httpx.Response(502, json={}, request=request), dict))
    assert host_failure(github) == HostFailure(502)
    assert host_failure(GitLabError("not found", status_code=404)) == HostFailure(404)
    assert host_failure(RuntimeError("no host")) is None


def test_a_kind_registers_once() -> None:
    with registered(_teapot()), pytest.raises(ValueError, match="teapot"):
        register_tracker(_teapot())
    with pytest.raises(ValueError, match="github"):
        register_tracker(
            TrackerEntry(
                kind="github",
                name="GitHub",
                keys=NUMERIC_KEYS,
                code_host=True,
                connection="github",
                build=tracker_entry("github").build,
                failure=tracker_entry("github").failure,
            )
        )
