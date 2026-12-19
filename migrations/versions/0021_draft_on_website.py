"""The draft moves from Discord to the website.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("competitions", sa.Column("draft_key", sa.String(length=64), nullable=True))
    op.create_index(op.f("ix_competitions_draft_key"), "competitions", ["draft_key"], unique=True)
    op.drop_column("competitions", "captains_can_pick")
    op.drop_column("guild_configs", "draft_channel_id")
    op.drop_column("team_members", "added_by_id")


def downgrade() -> None:
    op.add_column(
        "team_members",
        sa.Column("added_by_id", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("guild_configs", sa.Column("draft_channel_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "competitions",
        sa.Column("captains_can_pick", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.drop_index(op.f("ix_competitions_draft_key"), table_name="competitions")
    op.drop_column("competitions", "draft_key")
