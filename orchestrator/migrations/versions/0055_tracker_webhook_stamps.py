"""A tracker's own webhook stamps on its ticket source

A project whose tickets live on a tracker off the code host has two webhooks: the code host's and
the tracker's. Each now stamps its own columns, so neither readiness row reports the other's
health. Both start empty; a project already on such a tracker shows "no delivery yet" until its
next delivery.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ticket_source",
        sa.Column("tracker_webhook_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "ticket_source",
        sa.Column("tracker_webhook_failed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ticket_source", "tracker_webhook_failed_at")
    op.drop_column("ticket_source", "tracker_webhook_verified_at")
