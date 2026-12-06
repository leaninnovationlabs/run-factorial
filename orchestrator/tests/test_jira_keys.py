"""Jira Data Center issue keys: read from a reference or a branch, and checked against the project
they belong to, under the wider project keys an administrator can allow."""

from __future__ import annotations

import pytest

from orchestrator.adapters.keys import PrReference
from orchestrator.jira.keys import JIRA_KEYS, normalize_project_key


@pytest.mark.parametrize(
    "text",
    [
        "ABC-12",
        "A1-7",
        "ABCDEFGHIJ-1",
        "ABC-123456789012",
        "AB_C-12",
        "ABCDEFGHIJK-1",
        "A" + "B" * 254 + "-1",
    ],
)
def test_a_key_parses_as_written(text: str) -> None:
    assert JIRA_KEYS.parse(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "abc-12",
        "ABC-012",
        "A-1",
        "A" + "B" * 255 + "-1",
        "_AB-1",
        "ABC-12 ",
        "#12",
        "12",
        "ABC-1_2",
        "ABC-1234567890123",
        "1AB-2",
        "ABC-0",
        "",
    ],
)
def test_anything_else_is_no_key(text: str) -> None:
    assert JIRA_KEYS.parse(text) is None


@pytest.mark.parametrize(
    ("branch", "key"),
    [
        ("spec/ABC-12-add-login", "ABC-12"),
        ("impl/ABC-12", "ABC-12"),
        ("spec/ABC-12x-add", None),
        ("ABC-12", None),
        ("spec/abc-12-add", None),
        ("spec/AB_C-12-add-login", "AB_C-12"),
    ],
)
def test_a_key_is_read_from_a_branch(branch: str, key: str | None) -> None:
    assert JIRA_KEYS.in_branch(branch) == key


@pytest.mark.parametrize(
    ("key", "ref", "inside"),
    [("ABC-12", "ABC", True), ("ABCD-1", "ABC", False), ("AB-1", "ABC", False)],
)
def test_a_key_belongs_to_its_own_project_alone(key: str, ref: str, inside: bool) -> None:
    """A shared prefix is not the project."""
    assert JIRA_KEYS.in_source(key, ref) is inside


def test_a_key_is_shown_and_named_as_written() -> None:
    assert JIRA_KEYS.display("ABC-12") == "ABC-12"
    assert JIRA_KEYS.pr_reference("ABC-12") == PrReference("[ABC-12]", None)


def test_a_project_key_is_written_in_capitals() -> None:
    assert normalize_project_key(" abc ") == "ABC"
    assert normalize_project_key("A1") == "A1"
    assert normalize_project_key("ab_c") == "AB_C"
    assert normalize_project_key("ABCDEFGHIJK") == "ABCDEFGHIJK"


@pytest.mark.parametrize("ref", ["A", "1AB", "AB-C", "", "_AB", "A" + "B" * 255, "ABC 1"])
def test_anything_else_is_no_project_key(ref: str) -> None:
    with pytest.raises(ValueError, match="is not a Jira project key such as ABC"):
        normalize_project_key(ref)
