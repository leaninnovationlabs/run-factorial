"""An organization's billing entitlement: a trial, a paid period, and its weekly hours

All three stay NULL on existing rows: with billing on, an organization with neither a trial nor
a paid period is held, so the owner sets each row before enabling it.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organization", sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "organization", sa.Column("paid_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("organization", sa.Column("weekly_hours", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_organization_weekly_hours"), "organization", "weekly_hours >= 0"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_organization_weekly_hours"), "organization", type_="check")
    op.drop_column("organization", "weekly_hours")
    op.drop_column("organization", "paid_until")
    op.drop_column("organization", "trial_ends_at")
