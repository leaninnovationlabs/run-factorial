"""`adapters/people.py`: names in a process file are code-host logins, and a project's
`tracker_users` map translates them to the users of a tracker on another host, both ways."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from orchestrator.adapters.people import IDENTITY, People, people_for
from orchestrator.adapters.state import IssueState, SnapshotState
from orchestrator.api.readiness import tracker_users_item
from orchestrator.config import ProcessConfig
from orchestrator.db.models import Ticket
from orchestrator.worker.admission import _entry_result
from orchestrator.worker.templates import ticket_values
from tests.api_probes import MINI_PROCESS_YAML


def _config(**fields: Any) -> ProcessConfig:
    return ProcessConfig.model_validate({**yaml.safe_load(MINI_PROCESS_YAML), **fields})


def test_people_translate_case_insensitively_and_drop_unmapped() -> None:
    people = people_for(
        {"tracker_users": {"Alice": "acc-1", "bob": "acc-2"}}, code_host_tracker=False
    )
    assert people.tracker_user("alice") == "acc-1"
    assert people.login("acc-2") == "bob"
    assert people.login("acc-9") is None
    assert people.tracker_users(["ALICE", "carol", "bob"]) == ("acc-1", "acc-2")


def test_a_code_host_tracker_needs_no_map() -> None:
    people = people_for({"tracker_users": {"alice": "acc-1"}}, code_host_tracker=True)
    assert people.tracker_user("alice") == "alice" and people.login("alice") == "alice"


def test_a_tracker_on_another_host_with_no_map_matches_nobody() -> None:
    for settings in ({}, {"tracker_users": None}, {"tracker_users": ["alice"]}, None):
        people = people_for(settings, code_host_tracker=False)
        assert people.tracker_user("alice") is None
        assert people.login("alice") is None


def test_a_tracker_user_two_logins_name_is_nobodys() -> None:
    """The route refuses such a map; one written another way must still not pick a login, or a
    gate approver would be whichever of the two the map happened to list first."""
    people = people_for(
        {"tracker_users": {"alice": "acc-1", "mallory": "acc-1"}}, code_host_tracker=False
    )
    assert people.login("acc-1") is None
    assert people.tracker_user("mallory") == "acc-1"


def test_ticket_owner_is_the_code_host_login_of_the_first_assignee() -> None:
    ticket = Ticket(external_key="REF-12", owner_at_admission="acc-1")
    values = ticket_values(
        ticket,
        repo="acme/app",
        people=people_for({"tracker_users": {"alice": "acc-1"}}, code_host_tracker=False),
    )
    assert values == {"ticket": "REF-12", "ticket_owner": "alice", "repo": "acme/app"}
    assert (
        ticket_values(ticket, repo="acme/app", people=People({}, identity=False))["ticket_owner"]
        == ""
    )


async def test_admission_reads_the_owner_by_their_code_host_login() -> None:
    """No ticket row exists while `entry.when` is judged, so admission translates the issue's
    first assignee itself, as `ticket_values` does afterwards."""
    config = _config(entry={"when": 'ticket_label("owner:{ticket_owner}")', "step": "plan"})
    issue = IssueState(
        key="REF-1",
        title="",
        body="",
        state="open",
        labels=frozenset({"owner:alice"}),
        assignees=("acc-1",),
    )
    source = SnapshotState(repo="REF", issue_state=issue)
    people = People({"alice": "acc-1"}, identity=False)
    owned = await _entry_result(config, "REF", "REF-1", source, "acc-1", "bot", people)
    unmapped = await _entry_result(config, "REF", "REF-1", source, "acc-9", "bot", people)
    assert owned.value and not unmapped.value


def test_readiness_names_a_login_with_no_tracker_user() -> None:
    item = tracker_users_item(
        People({"alice": "acc-1"}, identity=False),
        {"simple": _config(roles={"spec_reviewers": ["alice", "carol"]})},
    )
    assert item is not None
    assert (item.key, item.state) == ("tracker_users", "warn")
    assert item.detail is not None and "carol" in item.detail and "alice" not in item.detail
    assert item.missing_logins == ["carol"]
    assert tracker_users_item(IDENTITY, {"simple": _config()}) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"terminal": {"step": "done", "actions": {"assign": ["Carol"]}}},
        {
            "steps": [
                {
                    "name": "plan",
                    "kind": "agent",
                    "agent": "mini-agent",
                    "next": "review",
                    "workspace": {"repo": "{repo}", "base": "main", "branch": "spec/{ticket}"},
                },
                {
                    "name": "review",
                    "kind": "human_gate",
                    "next": "done",
                    "gate": {
                        "type": "pr_approval",
                        "pr": {"head": "spec/{ticket}", "base": "main"},
                        "approvers": ["carol", "{ticket_owner}"],
                        "onApprove": {"merge": False},
                    },
                },
            ]
        },
    ],
    ids=["assign", "approvers"],
)
def test_readiness_reads_assign_and_approvers_and_skips_templates(fields: dict[str, Any]) -> None:
    item = tracker_users_item(People({"alice": "acc-1"}, identity=False), {"p": _config(**fields)})
    assert item is not None and item.state == "warn"
    assert item.detail is not None
    assert "carol" in item.detail.casefold() and "ticket_owner" not in item.detail


def test_readiness_is_ok_when_every_literal_login_has_a_tracker_user() -> None:
    item = tracker_users_item(
        People({"alice": "acc-1"}, identity=False),
        {"p": _config(roles={"reviewers": ["Alice", "{ticket_owner}"]})},
    )
    assert item is not None and item.state == "ok" and item.detail is None
    assert item.missing_logins is None
