"""ADLC config models — `process.yaml` and `agent.yaml` (design.md §4).

Field names are the YAML spelling (camelCase in `process.yaml`) exposed through aliases, so
Python stays snake_case. `extra="forbid"` everywhere: a typo'd key must fail admission loudly,
because the whole parsed `ProcessConfig` is snapshotted into `process_version.content` and then
governs a ticket for its entire life. Dump that snapshot with `by_alias=True`.

Shape and graph only — conditions are evaluated by `orchestrator.predicates`, templates expanded
by `orchestrator.config.templates`.
"""
