"""The deployment's egress hosts, as a table an admin edits

`egress_host` holds what `runtime_policy.DEFAULT_EGRESS_HOSTS` and the dashboard's Add menu held:
each host's label, whether a new project's list starts with it, and which menu entry offers it.
An admin edits it with SQL; no route writes it. The CHECKs hold the host to the shape
`runtime_policy` accepts, and keep a default out of the menu, which offers a removed default by
itself. Every project's list gets Docker Hub's three hosts, since every template now carries Docker
(decision 115), merged like 0053's registries. A list holding Go's proxy alone, which the old
menu added and which cannot finish a download, gets its checksum host.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-04
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: a revision must not change when the model's pattern does.
_PATTERN = r"^(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$"
# (host, purpose, menu_group, is_default); position is the order here.
_HOSTS = [
    ("registry.npmjs.org", "npm packages", None, True),
    ("registry.yarnpkg.com", "Yarn packages", None, True),
    ("repo.yarnpkg.com", "Yarn releases", None, True),
    ("pypi.org", "Python packages", None, True),
    ("files.pythonhosted.org", "Python package files", None, True),
    # Every template carries Docker (decision 115); a pull needs all three.
    ("registry-1.docker.io", "Docker Hub registry", None, True),
    ("auth.docker.io", "Docker Hub sign-in", None, True),
    ("production.cloudflare.docker.com", "Docker Hub image layers", None, True),
    ("production.cloudfront.docker.com", "Docker Hub image layers", None, True),
    ("proxy.golang.org", "Go modules", "Go modules", False),
    ("sum.golang.org", "Go checksums", "Go modules", False),
    ("crates.io", "Rust crates", "Rust crates", False),
    ("static.crates.io", "Rust crate files", "Rust crates", False),
    ("index.crates.io", "Rust crate index", "Rust crates", False),
    ("rubygems.org", "Ruby gems", "Ruby gems", False),
    ("repo.maven.apache.org", "Maven Central", "Maven", False),
    ("repo1.maven.org", "Maven Central", "Maven", False),
    ("cdn.playwright.dev", "Playwright browsers", "Playwright browsers", False),
    ("playwright.download.prss.microsoft.com", "Playwright browsers", "Playwright browsers", False),
]

# A host the old menu could add alone, and the hosts it needs to work.
_COMPLETIONS = {"proxy.golang.org": ["sum.golang.org"]}
_DOCKER_HUB = [
    "registry-1.docker.io",
    "auth.docker.io",
    "production.cloudflare.docker.com",
    "production.cloudfront.docker.com",
]


def upgrade() -> None:
    table = op.create_table(
        "egress_host",
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("menu_group", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(f"host ~ '{_PATTERN}'", name=op.f("ck_egress_host_host")),
        sa.CheckConstraint(
            "NOT (is_default AND menu_group IS NOT NULL)",
            name=op.f("ck_egress_host_default_not_in_menu"),
        ),
        sa.PrimaryKeyConstraint("host", name=op.f("pk_egress_host")),
    )
    op.bulk_insert(
        table,
        [
            {"host": h, "purpose": p, "menu_group": g, "is_default": d, "position": i}
            for i, (h, p, g, d) in enumerate(_HOSTS)
        ],
    )

    op.execute(
        sa.text(
            "UPDATE project SET settings = settings || jsonb_build_object('egress_allowlist', ("
            "SELECT jsonb_agg(DISTINCT host) FROM jsonb_array_elements_text("
            "CASE WHEN jsonb_typeof(settings->'egress_allowlist') = 'array' "
            "THEN settings->'egress_allowlist' ELSE '[]'::jsonb END || CAST(:hosts AS jsonb)"
            ") AS host WHERE host IS NOT NULL))"
        ).bindparams(hosts=json.dumps(_DOCKER_HUB))
    )
    for anchor, missing in _COMPLETIONS.items():
        op.execute(
            sa.text(
                "UPDATE project SET settings = jsonb_set(settings, '{egress_allowlist}', ("
                "SELECT jsonb_agg(DISTINCT host) FROM jsonb_array_elements_text("
                "settings->'egress_allowlist' || CAST(:missing AS jsonb)) AS host)) "
                "WHERE jsonb_typeof(settings->'egress_allowlist') = 'array' "
                "AND settings->'egress_allowlist' ? :anchor"
            ).bindparams(anchor=anchor, missing=json.dumps(missing))
        )


def downgrade() -> None:
    # The completed project lists stay: they cannot be told from an operator's choice.
    op.drop_table("egress_host")
