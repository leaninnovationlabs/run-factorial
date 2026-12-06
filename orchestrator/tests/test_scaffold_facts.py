"""Fact derivation: lane-scoped and per-agent, and what distinguishes a stacked lane."""

from __future__ import annotations

from orchestrator.config import parse_process
from orchestrator.config.scaffold.facts import (
    derive_agent_facts,
    derive_lane_facts,
    is_stacked,
)
from tests.scaffold_lanes import STACKED, UNSTACKED


def test_stacked_lane_is_detected():
    assert is_stacked(parse_process(STACKED, origin="t")) is True


def test_unstacked_lane_is_detected():
    assert is_stacked(parse_process(UNSTACKED, origin="t")) is False


def test_no_fact_names_a_branch():
    """Branch names reach an agent only through the runtime's workspace header."""
    for lane in (UNSTACKED, STACKED):
        config = parse_process(lane, origin="t")
        for name in ("plan-agent", "build-agent"):
            assert not set(derive_agent_facts(config, name)) & {
                "__BRANCH_PREFIX__",
                "__SPEC_PREFIX__",
                "__IMPL_PREFIX__",
            }


def test_base_branch_is_per_agent():
    config = parse_process(UNSTACKED, origin="t")
    assert derive_agent_facts(config, "build-agent")["__BASE_BRANCH__"] == "main"


def test_agent_name_is_supplied_per_agent():
    config = parse_process(UNSTACKED, origin="t")
    assert derive_agent_facts(config, "plan-agent")["__AGENT_NAME__"] == "plan-agent"


def test_specs_dir_reads_from_file_inputs():
    assert derive_lane_facts(parse_process(STACKED, origin="t"))["__SPECS_DIR__"] == "specs"


def test_unknown_agent_gets_lane_facts_only():
    facts = derive_agent_facts(parse_process(UNSTACKED, origin="t"), "nope")
    assert facts["__AGENT_NAME__"] == "nope"
