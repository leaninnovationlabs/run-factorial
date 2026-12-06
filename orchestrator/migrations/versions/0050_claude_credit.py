"""Which Claude key ran a run

`step_run.model_key` is `managed` when the deployment's Claude key ran it, `own` when the
runtime's did, and NULL on runs that used neither: the monthly Claude credit sums the managed
ones by end time (tech-stack decision 105). No backfill: no run used the deployment's key before.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0050
Revises: 0049
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("step_run", sa.Column("model_key", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_step_run_model_key"), "step_run", "model_key IN ('managed', 'own')"
    )
    op.create_index(
        "step_run_managed_model_ended_idx",
        "step_run",
        ["ended_at"],
        postgresql_where=sa.text("model_key = 'managed'"),
    )


def downgrade() -> None:
    op.drop_index("step_run_managed_model_ended_idx", table_name="step_run")
    op.drop_constraint(op.f("ck_step_run_model_key"), "step_run", type_="check")
    op.drop_column("step_run", "model_key")
