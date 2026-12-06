"""project.settings.forge agrees with a GitHub or GitLab ticket source

The Git source page now owns a project's host through `settings.forge`, and the API keeps a
GitHub or GitLab ticket source on that host. Older rows could disagree: the old Tickets form
wrote `forge: gitlab` and never cleared it on a switch back to GitHub, and a project made
through the API before the Git source page often has no key at all. Such a source decided the
host, so the key was not believed. This revision writes the source's kind into the key, so
every row says one thing and a host change is simply a change of the key. A project with no
ticket source, or a Jira one, keeps the key it has: there it already decides.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0045
Revises: 0044
Create Date: 2026-11-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE project
        SET settings = project.settings || jsonb_build_object('forge', ticket_source.kind)
        FROM ticket_source
        WHERE ticket_source.project_id = project.id
          AND ticket_source.kind IN ('github', 'gitlab')
          AND project.settings ->> 'forge' IS DISTINCT FROM ticket_source.kind
        """
    )


def downgrade() -> None:
    # Before this revision nothing believed the key on these rows, so there is nothing to restore.
    pass
