"""Wire models for the API.

Separate from both neighbours: the ORM (`orchestrator.db.models`) must be free to change columns
without breaking a client, and the ADLC config models (`orchestrator.config`) are a payload the
API carries, never its own vocabulary.

Keys are snake_case, matching the database and the docs. A config snapshot travelling through
here keeps `process.yaml`'s camelCase aliases and is not re-cased.

By section: `common` (base, health, board, events, cost), `tickets`, `dashboard`, `overview`,
`admin`, `runtimes`, `mcp`, `assistant`.
"""
