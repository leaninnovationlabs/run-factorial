"""ticket_source.kind names any registered tracker

A tracker registers itself in the orchestrator's code (`adapters.registry`), so the code decides
which kinds exist and no CHECK names them. No row changes.

The downgrade refuses while a source names a kind outside 'github', 'jira' and 'gitlab': the
restored CHECK could not hold, and the older image has no adapter for that tracker.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SHIPPED = "kind IN ('github', 'jira', 'gitlab')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_ticket_source_kind"), "ticket_source", type_="check")


def downgrade() -> None:
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM ticket_source WHERE NOT ({_SHIPPED})) THEN "
        "RAISE EXCEPTION 'revision 0051 cannot be downgraded while a ticket source names a "
        "tracker other than github, jira or gitlab'; END IF; END $$"
    )
    op.create_check_constraint(op.f("ck_ticket_source_kind"), "ticket_source", _SHIPPED)
