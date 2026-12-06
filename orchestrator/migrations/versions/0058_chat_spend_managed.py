"""Managed chat spend in the durable ledger

The monthly Claude credit counts managed assistant turns. `chat_turn` goes with its conversation,
and a person can delete a conversation, so the credit reads `chat_spend` instead: it gains the
managed turns' cost and tokens, which `chat_turn_record_spend` adds as deltas. The trigger also
fires on a token change now, and on a managed turn records tokens even when no cost is known; an
own-key turn is recorded exactly as before.

Hand-written, both directions, like every revision before it (tech-stack.md decision 2).

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("managed_cost_usd", "managed_input_tokens", "managed_output_tokens")

_WITH_MANAGED = (
    "CREATE OR REPLACE FUNCTION chat_turn_record_spend() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE delta numeric; managed numeric := 0; d_in bigint := 0; d_out bigint := 0; "
    "BEGIN "
    "delta := NEW.cost_usd - coalesce(OLD.cost_usd, 0); "
    "IF NEW.model_key = 'managed' THEN "
    "managed := coalesce(NEW.cost_usd, 0) - coalesce(OLD.cost_usd, 0); "
    "d_in := coalesce(NEW.input_tokens, 0) - coalesce(OLD.input_tokens, 0); "
    "d_out := coalesce(NEW.output_tokens, 0) - coalesce(OLD.output_tokens, 0); "
    "END IF; "
    "IF coalesce(delta, 0) = 0 AND managed = 0 AND d_in = 0 AND d_out = 0 THEN "
    "RETURN NULL; END IF; "
    "INSERT INTO chat_spend (organization_id, owner, day, cost_usd, "
    "managed_cost_usd, managed_input_tokens, managed_output_tokens) "
    "SELECT c.organization_id, c.owner, "
    "(coalesce(NEW.started_at, now()) AT TIME ZONE 'UTC')::date, coalesce(delta, 0), "
    "managed, d_in, d_out "
    "FROM chat_conversation c WHERE c.id = NEW.conversation_id "
    "ON CONFLICT (organization_id, owner, day) DO UPDATE SET "
    "cost_usd = chat_spend.cost_usd + EXCLUDED.cost_usd, "
    "managed_cost_usd = chat_spend.managed_cost_usd + EXCLUDED.managed_cost_usd, "
    "managed_input_tokens = chat_spend.managed_input_tokens + EXCLUDED.managed_input_tokens, "
    "managed_output_tokens = chat_spend.managed_output_tokens + EXCLUDED.managed_output_tokens; "
    "RETURN NULL; END $$"
)
#: Revision 0027's body, verbatim.
_BEFORE = (
    "CREATE OR REPLACE FUNCTION chat_turn_record_spend() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE delta numeric; "
    "BEGIN "
    "delta := NEW.cost_usd - coalesce(OLD.cost_usd, 0); "
    "IF delta IS NULL OR delta = 0 THEN RETURN NULL; END IF; "
    "INSERT INTO chat_spend (organization_id, owner, day, cost_usd) "
    "SELECT c.organization_id, c.owner, "
    "(coalesce(NEW.started_at, now()) AT TIME ZONE 'UTC')::date, delta "
    "FROM chat_conversation c WHERE c.id = NEW.conversation_id "
    "ON CONFLICT (organization_id, owner, day) "
    "DO UPDATE SET cost_usd = chat_spend.cost_usd + EXCLUDED.cost_usd; "
    "RETURN NULL; END $$"
)


def _trigger(columns: str) -> None:
    op.execute("DROP TRIGGER chat_turn_record_spend ON chat_turn")
    op.execute(
        f"CREATE TRIGGER chat_turn_record_spend AFTER INSERT OR UPDATE OF {columns} "
        "ON chat_turn FOR EACH ROW EXECUTE FUNCTION chat_turn_record_spend()"
    )


def upgrade() -> None:
    op.add_column(
        "chat_spend",
        sa.Column("managed_cost_usd", sa.Numeric(10, 4), server_default="0", nullable=False),
    )
    for column in _COLUMNS[1:]:
        op.add_column(
            "chat_spend", sa.Column(column, sa.BigInteger(), server_default="0", nullable=False)
        )
    op.execute(_WITH_MANAGED)
    _trigger("cost_usd, input_tokens, output_tokens")
    # The credit reads the ledger now; nothing else sums turns by end time.
    op.drop_index("chat_turn_managed_model_ended_idx", table_name="chat_turn")


def downgrade() -> None:
    op.create_index(
        "chat_turn_managed_model_ended_idx",
        "chat_turn",
        ["ended_at"],
        postgresql_where=sa.text("model_key = 'managed'"),
    )
    _trigger("cost_usd")
    op.execute(_BEFORE)
    for column in reversed(_COLUMNS):
        op.drop_column("chat_spend", column)
