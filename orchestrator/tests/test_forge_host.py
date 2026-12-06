"""Where a project's forge answers: its API, GraphQL and git hosts, from its settings."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from orchestrator.factorial.runtime_policy import SettingsInvalid, validate_settings
from orchestrator.forge.host import forge_host, forge_host_for_settings, github_origin
from orchestrator.forge.hosts import HostRefused, check_project_github

PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"


def _project(settings: dict[str, Any]) -> Any:
    return SimpleNamespace(settings=settings)


def test_github_with_no_base_url_is_github_com() -> None:
    host = forge_host(_project({}))
    assert host.kind == "github"
    assert host.web_origin == "https://github.com"
    assert host.api_url == "https://api.github.com"
    assert host.graphql_url == "https://api.github.com/graphql"
    assert host.git_host == "github.com"
    assert host.ca_pem is None
    assert host.display().origin == "https://github.com"


def test_github_enterprise_server_answers_under_its_own_origin() -> None:
    host = forge_host(
        _project({"github": {"base_url": "https://ghe.corp.example/", "ca_bundle": PEM}})
    )
    assert host.web_origin == "https://ghe.corp.example"
    assert host.api_url == "https://ghe.corp.example/api/v3"
    assert host.graphql_url == "https://ghe.corp.example/api/graphql"
    assert host.git_host == "ghe.corp.example"
    assert host.ca_pem == PEM
    assert host.display().origin == "https://ghe.corp.example"


def test_gitlab_answers_under_its_api_prefix() -> None:
    host = forge_host_for_settings(
        "gitlab", {"gitlab": {"base_url": "https://gitlab.corp.example:8443"}}
    )
    assert host.kind == "gitlab"
    assert host.api_url == "https://gitlab.corp.example:8443/api/v4"
    assert host.graphql_url == "https://gitlab.corp.example:8443/api/graphql"
    assert host.git_host == "gitlab.corp.example:8443"


def test_a_github_project_ignores_a_gitlab_bag_left_behind() -> None:
    host = forge_host_for_settings(
        None, {"forge": "github", "gitlab": {"base_url": "https://gitlab.corp.example"}}
    )
    assert host.api_url == "https://api.github.com"


@pytest.mark.parametrize(
    "bag",
    [
        {"base_url": "https://127.0.0.1"},
        {"base_url": "https://169.254.169.254"},
        {"base_url": "https://ghe.example?x=1"},
        {"base_url": "ftp://ghe.example"},
        {"base_url": 3},
        {"ca_bundle": 3},
        {"ca_bundle": "/etc/ssl/x.pem"},
        {"base_url": "https://ghe.example.com/ui/"},
        {"base_url": "https://u:p@ghe.example.com"},
        {"base_url": "https://ghe.example.com/#x"},
    ],
)
def test_a_github_host_inside_the_deployment_is_refused(bag: dict[str, Any]) -> None:
    with pytest.raises(HostRefused):
        check_project_github({"github": bag}, multi_org=False)


def test_plain_http_a_private_address_and_a_ca_path_are_refused_only_under_multi_org() -> None:
    for bag in (
        {"base_url": "http://ghe.corp.example"},
        {"base_url": "https://10.0.0.5"},
    ):
        check_project_github({"github": bag}, multi_org=False)
        with pytest.raises(HostRefused):
            check_project_github({"github": bag}, multi_org=True)


def test_a_settings_write_refuses_a_github_host_the_clients_would_refuse() -> None:
    with pytest.raises(SettingsInvalid):
        validate_settings({"github": {"base_url": "https://127.0.0.1"}})
    from tests.test_github_enterprise_host import _self_signed

    validate_settings(
        {"github": {"base_url": "https://ghe.corp.example", "ca_bundle": _self_signed()}}
    )


@pytest.mark.parametrize("origin", ["https://GitHub.com", "https://github.com:443/"])
def test_github_com_is_recognised_in_any_spelling(origin: str) -> None:
    assert forge_host(_project({"github": {"base_url": origin}})).api_url == (
        "https://api.github.com"
    )


def test_a_server_origin_is_stored_without_its_slash_or_default_port() -> None:
    assert github_origin("https://GHE.example.com:443/") == "https://ghe.example.com"
    assert github_origin("https://ghe.example.com:8443") == "https://ghe.example.com:8443"


def test_the_operator_gitlab_ca_follows_only_the_operator_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project on gitlab.com beside the operator's private GitLab is on public CAs: handed the
    operator's CA, every sandbox run of it would be refused as a private-CA server."""
    from orchestrator.settings import get_settings

    monkeypatch.setenv("FACTORIAL_GITLAB__BASE_URL", "https://gitlab.corp.example")
    monkeypatch.setenv("FACTORIAL_GITLAB__CA_PEM", PEM)
    get_settings.cache_clear()
    try:
        own = forge_host_for_settings("gitlab", {})
        public = forge_host_for_settings("gitlab", {"gitlab": {"base_url": "https://gitlab.com"}})
    finally:
        get_settings.cache_clear()
    assert own.ca_pem == PEM
    assert public.ca_pem is None
