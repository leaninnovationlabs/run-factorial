"""A run's Factorial token

`gateway_token` is the authority for every request on the run gateway (design.md §7.21): the
token only finds its row, and the row's grants, expiry and revocation, with its run's state,
decide the call. The row keeps the token's sha256, never the token. A row goes only with its
run (ON DELETE CASCADE). No `updated_at`, so no trigger: a revocation carries its own time.
`gateway_token_step_run_idx` serves revoking a run's tokens. No row is written here.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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


def downgrade() -> None:
    op.drop_index("gateway_token_step_run_idx", table_name="gateway_token")
    op.drop_table("gateway_token")
