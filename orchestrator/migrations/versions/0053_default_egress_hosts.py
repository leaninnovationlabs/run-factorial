"""Seed each project's egress list with the package registries

The deployment's list is now empty by default, and each project holds the registries in its
own `settings.egress_allowlist`, where an operator may remove one. Every project reached them
through the deployment list before, so each one gets them, added to whatever list it already has.
A list that is not an array, and a null host in one, are dropped.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-03
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy: a revision must not change when runtime_policy.DEFAULT_EGRESS_HOSTS does.
_HOSTS = [
    "registry.npmjs.org",
    "registry.yarnpkg.com",
    "repo.yarnpkg.com",
    "pypi.org",
    "files.pythonhosted.org",
]


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE project SET settings = settings || jsonb_build_object('egress_allowlist', ("
            "SELECT jsonb_agg(DISTINCT host) FROM jsonb_array_elements_text("
            "CASE WHEN jsonb_typeof(settings->'egress_allowlist') = 'array' "
            "THEN settings->'egress_allowlist' ELSE '[]'::jsonb END || CAST(:hosts AS jsonb)"
            ") AS host WHERE host IS NOT NULL))"
        ).bindparams(hosts=json.dumps(_HOSTS))
    )


def downgrade() -> None:
    # The seeded lists stay: after this revision they cannot be told from an operator's choice.
    pass
