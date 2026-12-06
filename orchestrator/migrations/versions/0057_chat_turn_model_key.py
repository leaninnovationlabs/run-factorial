"""Which Claude key ran an assistant turn

`chat_turn.model_key` is `managed` when the deployment's lent Claude key ran the turn and `own`
when the organization's sign-in did; NULL on turns from before. The partial index serves the
monthly Claude credit, which sums managed spend by end time as it does `step_run`'s (0050).
`chat_turn` has no organization column: a sum joins its conversation for that.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_turn", sa.Column("model_key", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_chat_turn_model_key"), "chat_turn", "model_key IN ('managed', 'own')"
    )
    op.create_index(
        "chat_turn_managed_model_ended_idx",
        "chat_turn",
        ["ended_at"],
        postgresql_where=sa.text("model_key = 'managed'"),
    )


def downgrade() -> None:
    op.drop_index("chat_turn_managed_model_ended_idx", table_name="chat_turn")
    op.drop_constraint(op.f("ck_chat_turn_model_key"), "chat_turn", type_="check")
    op.drop_column("chat_turn", "model_key")
