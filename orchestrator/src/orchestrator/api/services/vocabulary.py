"""The closed registries process config may reference.

Config may only REFERENCE these; adding to any of them is a code change. The builder's pickers and
the MCP vocabulary tool are both served this, so no client hardcodes a copy that drifts.
"""

from __future__ import annotations

from functools import cache

from orchestrator.adapters.labels import (
    LABEL_BLOCKED,
    LABEL_DONE,
    LABEL_EXIT,
    LABEL_INTERRUPTED,
    LABEL_WAITING,
    step_label,
)
from orchestrator.api.schemas.admin import PredicateOut, VocabularyOut
from orchestrator.config import (
    ACTION_NAMES,
    BARE_INPUT_SOURCES,
    KNOWN_PLACEHOLDERS,
    PREDICATE_ARITY,
    STEP_KINDS,
    AgentManifest,
    McpJsonFile,
    ProcessConfig,
)
from orchestrator.config.templates import ROLE_PREFIX
from orchestrator.predicates.words import predicate_args


@cache
def config_vocabulary() -> VocabularyOut:
    released = [LABEL_INTERRUPTED, LABEL_WAITING, LABEL_EXIT]
    return VocabularyOut(
        predicates=[
            PredicateOut(
                name=name, min_args=low, max_args=high, args=list(predicate_args(name))
            )
            for name, (low, high) in sorted(PREDICATE_ARITY.items())
        ],
        actions=sorted(ACTION_NAMES),
        placeholders=sorted([*KNOWN_PLACEHOLDERS, f"{ROLE_PREFIX}<name>"]),
        input_sources=sorted(BARE_INPUT_SOURCES),
        compositions=["all", "any", "not"],
        step_kinds=list(STEP_KINDS),
        labels=[step_label("<step>"), LABEL_BLOCKED, *released, LABEL_DONE],
        released_by_removal=released,
        schemas={
            "process": ProcessConfig.model_json_schema(),
            "agent": AgentManifest.model_json_schema(),
            "mcp_json": McpJsonFile.model_json_schema(by_alias=True),
        },
    )
