"""What a run is told about its ticket: the path its `factorial-ticket` command takes, and the
values its instructions name the ticket by, both from the project's pairing and the tracker's
key grammar."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from orchestrator.adapters.bindings import Bindings, ProjectBindings, TrackerPort
from orchestrator.adapters.keys import NUMERIC_KEYS, KeyGrammar
from orchestrator.config import PROMPT_PLACEHOLDERS, expand_prompt
from orchestrator.worker.ticket_access import run_prompt_values, ticket_run_env
from tests.reference_tracker import REFERENCE_KEYS


def bindings(
    tracker_kind: str, forge_kind: str, tracker_ref: str, code_repo: str, keys: KeyGrammar
) -> ProjectBindings:
    tracker = cast(TrackerPort, SimpleNamespace(kind=tracker_kind, keys=keys))
    forge = cast(Any, SimpleNamespace(kind=forge_kind))
    return ProjectBindings(Bindings(tracker, forge), code_repo=code_repo, tracker_ref=tracker_ref)


def _plain(env: dict[str, Any]) -> dict[str, str]:
    return {name: value.get_secret_value() for name, value in env.items()}


@pytest.mark.parametrize("kind", ["github", "gitlab"])
def test_a_ticket_in_the_code_repository_takes_the_forge_path(kind: str) -> None:
    env = ticket_run_env(bindings(kind, kind, "acme/app", "acme/app", NUMERIC_KEYS), "12")
    assert _plain(env) == {
        "FACTORIAL_TICKET_KEY": "12",
        "FACTORIAL_TICKET_PATH": "forge",
        "FACTORIAL_TICKET_REPO": "acme/app",
    }


def test_the_forge_path_names_the_ticket_sources_repository_as_it_is_written() -> None:
    """The command addresses the issue in the tracker's reference, which matched the code
    repository ignoring case."""
    env = ticket_run_env(bindings("github", "github", "Acme/App", "acme/app", NUMERIC_KEYS), "12")
    assert env["FACTORIAL_TICKET_REPO"].get_secret_value() == "Acme/App"


@pytest.mark.parametrize(
    ("kind", "ref", "key", "keys"),
    [
        ("github", "acme/issues", "12", NUMERIC_KEYS),
        ("reference", "REF", "REF-12", REFERENCE_KEYS),
    ],
    ids=["separate-issues-repository", "another-tracker"],
)
def test_every_other_ticket_takes_the_none_path_and_names_no_repository(
    kind: str, ref: str, key: str, keys: KeyGrammar
) -> None:
    env = ticket_run_env(bindings(kind, "github", ref, "acme/app", keys), key)
    assert _plain(env) == {"FACTORIAL_TICKET_KEY": key, "FACTORIAL_TICKET_PATH": "none"}


def test_the_prompt_values_come_from_the_trackers_grammar() -> None:
    assert run_prompt_values(
        bindings("github", "github", "acme/app", "acme/app", NUMERIC_KEYS), "12"
    ) == {
        "ticket_display": "#12",
        "pr_title_prefix": "[Issue #12]",
        "pr_closing_line": "Closes #12.",
    }
    assert run_prompt_values(
        bindings("reference", "github", "REF", "acme/app", REFERENCE_KEYS), "REF-12"
    ) == {"ticket_display": "REF-12", "pr_title_prefix": "[REF-12]", "pr_closing_line": ""}


@pytest.mark.parametrize("kind", ["github", "gitlab"])
def test_a_separate_issues_repository_is_named_with_its_repository_and_closes_nothing(
    kind: str,
) -> None:
    """In a pull request of the code repository, `#12` names that repository's issue 12, which
    the host links and notes as mentioned, and `Closes #12.` would close it. Neither is the
    ticket."""
    values = run_prompt_values(bindings(kind, kind, "acme/issues", "acme/app", NUMERIC_KEYS), "12")
    assert values == {
        "ticket_display": "acme/issues#12",
        "pr_title_prefix": "[Issue acme/issues#12]",
        "pr_closing_line": "",
    }


def test_the_prompt_values_are_exactly_the_names_a_prompt_may_use() -> None:
    values = run_prompt_values(
        bindings("github", "github", "acme/app", "acme/app", NUMERIC_KEYS), "12"
    )
    assert set(values) == PROMPT_PLACEHOLDERS


def test_only_the_three_ticket_values_are_substituted() -> None:
    text = (
        '{pr_title_prefix} Plan: x\n{ticket} {slug} {"a": 1} {roles.x} {repo} {ticket_display}\n'
        "{pr_closing_line}"
    )
    values = {
        "pr_title_prefix": "[Issue #12]",
        "pr_closing_line": "Closes #12.",
        "ticket_display": "#12",
        "ticket": "12",
        "repo": "acme/app",
    }
    assert expand_prompt(text, values) == (
        '[Issue #12] Plan: x\n{ticket} {slug} {"a": 1} {roles.x} {repo} #12\nCloses #12.'
    )


def test_a_value_is_written_as_it_is_and_never_expanded_again() -> None:
    values = {"pr_title_prefix": "{pr_closing_line}", "pr_closing_line": "Closes #12."}
    assert expand_prompt("{pr_title_prefix}", values) == "{pr_closing_line}"
