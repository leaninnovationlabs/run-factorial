"""Drop the run gateway's tokens

The run gateway is removed (tech-stack decision 112), and with it the only reader and writer
of `gateway_token`. Its rows are dropped with it: each named a run's one-hour token, and no run
reaches the gateway any more. The downgrade recreates the table empty, as 0052 made it.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("gateway_token_step_run_idx", table_name="gateway_token")
    op.drop_table("gateway_token")


def downgrade() -> None:
    op.create_table(
        "gateway_token",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("step_run_id", sa.BigInteger(), nullable=False),
        sa.Column("token_sha256", sa.Text(), nullable=False),
        sa.Column(
            "grants",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["step_run_id"],
            ["step_run.id"],
            name=op.f("fk_gateway_token_step_run_id_step_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_gateway_token")),
        sa.UniqueConstraint("token_sha256", name=op.f("uq_gateway_token_token_sha256")),
    )
    op.create_index("gateway_token_step_run_idx", "gateway_token", ["step_run_id"])
