from __future__ import annotations

from typing import get_args

from orchestrator.api.services.vocabulary import config_vocabulary
from orchestrator.config import PREDICATE_ARITY, Step
from orchestrator.github import projector


def test_vocabulary_lists_every_step_kind_label_and_schema() -> None:
    out = config_vocabulary()
    union = get_args(get_args(Step)[0])
    kinds = {get_args(m.model_fields["kind"].annotation)[0] for m in union}
    assert kinds and kinds <= set(out.step_kinds)
    constants = {
        value
        for name, value in vars(projector).items()
        if name.startswith("LABEL_") and name != "LABEL_PREFIX" and isinstance(value, str)
    }
    assert constants and constants <= set(out.labels)
    assert set(out.released_by_removal) <= set(out.labels)
    assert set(out.schemas) == {"process", "agent", "mcp_json"}
    assert "roles.<name>" in out.placeholders
    for predicate in out.predicates:
        low, high = PREDICATE_ARITY[predicate.name]
        assert len([a for a in predicate.args if not a.endswith("?")]) == low
        assert len(predicate.args) == high
