"""Stripe's ids on an organization, and its billing history

`stripe_customer_id` is unique: a webhook names a customer, and that must find one organization.
`billing_event` is append-only, as `event` is, which cannot hold it (`project_id` is NOT NULL).

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("organization", sa.Column("stripe_customer_id", sa.Text(), nullable=True))
    op.add_column("organization", sa.Column("stripe_subscription_id", sa.Text(), nullable=True))
    op.create_unique_constraint(
        op.f("uq_organization_stripe_customer_id"), "organization", ["stripe_customer_id"]
    )
    op.create_table(
        "billing_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("organization_id", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            name=op.f("fk_billing_event_organization_id_organization"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_event")),
    )
    op.create_index("billing_event_organization_idx", "billing_event", ["organization_id", "id"])


def downgrade() -> None:
    op.drop_table("billing_event")
    op.drop_constraint(op.f("uq_organization_stripe_customer_id"), "organization", type_="unique")
    op.drop_column("organization", "stripe_subscription_id")
    op.drop_column("organization", "stripe_customer_id")
