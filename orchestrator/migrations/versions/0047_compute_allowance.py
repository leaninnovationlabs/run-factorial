"""A weekly managed-compute allowance: who created an organization, and whose key ran a run

`organization.free_compute` says whether the allowance applies; existing organizations keep it
on. `organization.created_by_user_id` is backfilled only where an owner's `added_by` is that
owner's own email, which is how the create route records its creator; seeded and invited
owners do not match. `step_run.sandbox_key` records whose E2B key ran a run, and stays NULL on
history, so only runs from here on count. The two partial indexes serve the allowance's sums.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organization",
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_organization_created_by_user_id_app_user"),
        "organization",
        "app_user",
        ["created_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "organization",
        sa.Column("free_compute", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.execute(
        """
        UPDATE organization o SET created_by_user_id = (
            SELECT m.user_id
            FROM organization_member m
            JOIN role r ON r.id = m.role_id AND r.key = 'owner'
            JOIN app_user u ON u.id = m.user_id
            WHERE m.organization_id = o.id AND m.added_by = u.email
            ORDER BY m.created_at, m.user_id
            LIMIT 1
        )
        WHERE o.slug <> 'default'
        """
    )
    op.add_column("step_run", sa.Column("sandbox_key", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_step_run_sandbox_key"), "step_run", "sandbox_key IN ('managed', 'own')"
    )
    op.create_index(
        "step_run_managed_ended_idx",
        "step_run",
        ["ended_at"],
        postgresql_where=sa.text("sandbox_key = 'managed'"),
    )
    op.create_index(
        "event_session_marks_idx",
        "event",
        ["step_run_id", "id"],
        postgresql_where=sa.text(
            "type IN ('agent_interrupted', 'agent_parked', 'agent_resumed')"
        ),
    )


def downgrade() -> None:
    op.drop_index("event_session_marks_idx", table_name="event")
    op.drop_index("step_run_managed_ended_idx", table_name="step_run")
    op.drop_constraint(op.f("ck_step_run_sandbox_key"), "step_run", type_="check")
    op.drop_column("step_run", "sandbox_key")
    op.drop_column("organization", "free_compute")
    op.drop_constraint(
        op.f("fk_organization_created_by_user_id_app_user"), "organization", type_="foreignkey"
    )
    op.drop_column("organization", "created_by_user_id")
