"""A person's sign-in to the deployment's GitHub App can prove which repositories they administer

`github_repo_proof` holds, for ten minutes, the repositories GitHub said a person administers and
the deployment's App is installed on (mode `factorial`). One row per person and organization, and
it answers only the dashboard session that made it. The token GitHub gave the sign-in is never
stored: this list, with its expiry on the database's clock, is all that is kept of it. It goes
with its account or its organization.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0046
Revises: 0045
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "github_repo_proof",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("organization_id", sa.BigInteger(), nullable=False),
        sa.Column("session_key", sa.Text(), nullable=False),
        sa.Column("github_login", sa.Text(), nullable=False),
        sa.Column("repositories", postgresql.JSONB(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_github_repo_proof_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            name=op.f("fk_github_repo_proof_organization_id_organization"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_github_repo_proof")),
        sa.UniqueConstraint(
            "user_id",
            "organization_id",
            name=op.f("uq_github_repo_proof_user_id_organization_id"),
        ),
    )
    op.create_index("github_repo_proof_organization_idx", "github_repo_proof", ["organization_id"])
    op.create_index("github_repo_proof_expires_idx", "github_repo_proof", ["expires_at"])


def downgrade() -> None:
    op.drop_table("github_repo_proof")
