"""Donor messages can be posted before a competition exists (held donations).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("competition_messages", sa.Column("guild_id", sa.BigInteger(), nullable=True))
    op.create_index(op.f("ix_competition_messages_guild_id"), "competition_messages", ["guild_id"])
    op.alter_column("competition_messages", "competition_id", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM competition_messages WHERE competition_id IS NULL")
    op.alter_column("competition_messages", "competition_id", nullable=False)
    op.drop_index(op.f("ix_competition_messages_guild_id"), table_name="competition_messages")
    op.drop_column("competition_messages", "guild_id")
