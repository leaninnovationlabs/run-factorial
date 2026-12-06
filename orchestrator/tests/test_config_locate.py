"""Where a config problem is: the loader's issues and the lines `config.locate` finds for them."""

from __future__ import annotations

import pytest

from orchestrator.config import ConfigError, parse_process
from orchestrator.config.locate import Locator, locate_issues, parse_loc

PROCESS = """\
specVersion: factorial/v1
kind: Process
name: t
runtime: claude-api
defaults:
  timeout: 1h
  onFailure:
    escalate:
      comment: |
        Stopped at {step}.
        Remove the label to retry.

entry:
  when: { all: [ticket_label("factorial:new")] }
  step: plan
steps:
  - name: plan
    kind: agent
    agent: plan-agent
    next: done
    workspace:
      repo: "{repo}"
      base: main
      branch: "spec/{ticket}-{slug}"
    postconditions:
      all:
        - branch_exists("spec/{ticket}-*")
        - pr_open("spec/{ticket}-*", "main")
    # The reviewer is the ticket's owner.
    onSuccess:
      comment: "Spec ready: {pr_url}"
terminal:
  step: done
"""


def _line(text: str, needle: str) -> int:
    """The 1-based line of the one line holding `needle`."""
    (found,) = [n for n, line in enumerate(text.split("\n"), 1) if needle in line]
    return found


def _issues(text: str) -> list[tuple[str, int | None, int | None]]:
    with pytest.raises(ConfigError) as caught:
        parse_process(text, origin="test")
    return [
        (issue.message, issue.line, issue.end_line)
        for issue in locate_issues(text, caught.value.issues)
    ]


def test_the_sample_parses() -> None:
    parse_process(PROCESS, origin="test")


def test_a_lint_loc_names_steps_and_indexes() -> None:
    assert parse_loc("steps[plan].onSuccess.comment") == ("steps", "plan", "onSuccess", "comment")
    assert parse_loc("entry.when.all[0]") == ("entry", "when", "all", 0)


def test_an_unknown_predicate_marks_its_own_line() -> None:
    text = PROCESS.replace('branch_exists("spec', 'branch_exist("spec')
    ((message, line, end_line),) = _issues(text)
    assert message.startswith("Unknown predicate 'branch_exist'.")
    assert line == end_line == _line(text, "branch_exist(")


def test_a_steps_kind_is_its_tag_not_its_agent_key() -> None:
    """Pydantic puts the union's tag (`agent`, the step's kind) after the step's index. An agent
    step also has an `agent:` key, and a path that finds nothing past the tag must not stop on
    that key."""
    text = PROCESS.replace(
        '    workspace:\n      repo: "{repo}"\n      base: main\n'
        '      branch: "spec/{ticket}-{slug}"\n',
        "",
    )
    ((message, line, end_line),) = _issues(text)
    assert message == "Field required."
    assert line == end_line == _line(text, "- name: plan")


def test_a_missing_key_marks_the_first_line_of_what_lacks_it() -> None:
    text = PROCESS.replace('      repo: "{repo}"\n', "")
    ((message, line, end_line),) = _issues(text)
    assert message == "Field required."
    assert line == end_line == _line(text, "workspace:")


def test_a_wrong_kind_marks_the_kind_line() -> None:
    text = PROCESS.replace("    kind: agent\n", "    kind: agnt\n")
    ((_, line, end_line),) = _issues(text)
    assert line == end_line == _line(text, "kind: agnt")


def test_each_graph_problem_is_its_own_issue_at_its_own_line() -> None:
    text = PROCESS.replace("    next: done\n", "    next: dnoe\n").replace(
        "  step: plan\n", "  step: plna\n"
    )
    with pytest.raises(ConfigError) as caught:
        parse_process(text, origin="test")
    # The one message every other reader gets is the same as before.
    assert "entry.step 'plna' is not a step." in caught.value.detail
    assert "Step 'plan': next 'dnoe' is not a step." in caught.value.detail
    located = {message: line for message, line, _ in _issues(text)}
    assert located["entry.step 'plna' is not a step."] == _line(text, "step: plna")
    assert located["Step 'plan': next 'dnoe' is not a step."] == _line(text, "next: dnoe")


def test_a_yaml_error_keeps_the_line_the_parser_named() -> None:
    text = PROCESS.replace("    agent: plan-agent\n", "    agent: plan-agent\n   next x\n")
    ((message, line, end_line),) = _issues(text)
    assert message.startswith(f"The file is not valid YAML at line {line},")
    assert line == end_line == _line(text, "   next x")


def test_a_block_ends_on_its_last_line_not_on_the_next_key() -> None:
    locator = Locator(PROCESS)
    assert locator.lines(parse_loc("steps[plan].postconditions")) == (
        _line(PROCESS, "postconditions:"),
        _line(PROCESS, "pr_open("),
    )


def test_a_block_scalar_ends_on_its_last_text_line() -> None:
    locator = Locator(PROCESS)
    assert locator.lines(parse_loc("defaults.onFailure.escalate.comment")) == (
        _line(PROCESS, "comment: |"),
        _line(PROCESS, "Remove the label"),
    )
    without_break = PROCESS[: PROCESS.index("\nentry:")].rstrip("\n")
    assert Locator(without_break).lines(parse_loc("defaults.onFailure.escalate.comment")) == (
        _line(PROCESS, "comment: |"),
        _line(PROCESS, "Remove the label"),
    )


def test_a_path_the_file_does_not_hold_marks_nothing() -> None:
    assert Locator(PROCESS).lines(("roles", "reviewers")) is None
    assert Locator("steps: [\n").lines(("steps",)) is None


def test_a_list_emptied_by_its_failing_item_is_not_a_second_problem() -> None:
    text = PROCESS.replace('branch_exists("spec', 'branch_exist("spec')
    with pytest.raises(ConfigError) as caught:
        parse_process(text, origin="test")
    assert "steps: Tuple should have at least 1 item" in caught.value.detail
    assert [issue.loc[0] for issue in caught.value.issues] == ["steps"]
    assert len(caught.value.issues) == 1
