"""Pending buy-ins can be recorded before a competition exists (for the next one).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("pending_buy_ins", sa.Column("guild_id", sa.BigInteger(), nullable=True))
    op.execute(
        "UPDATE pending_buy_ins p SET guild_id = c.guild_id "
        "FROM competitions c WHERE c.id = p.competition_id"
    )
    op.alter_column("pending_buy_ins", "guild_id", nullable=False)
    op.create_index(op.f("ix_pending_buy_ins_guild_id"), "pending_buy_ins", ["guild_id"])
    op.alter_column("pending_buy_ins", "competition_id", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM pending_buy_ins WHERE competition_id IS NULL")
    op.alter_column("pending_buy_ins", "competition_id", nullable=False)
    op.drop_index(op.f("ix_pending_buy_ins_guild_id"), table_name="pending_buy_ins")
    op.drop_column("pending_buy_ins", "guild_id")
