"""Buy-ins recorded by Hosts before the player signed up.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pending_buy_ins",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "competition_id",
            sa.Integer(),
            sa.ForeignKey("competitions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("discord_user_id", sa.BigInteger(), nullable=False),
        sa.Column("bought_in_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bought_in_by_id", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("competition_id", "discord_user_id"),
    )
    op.create_index(
        op.f("ix_pending_buy_ins_competition_id"), "pending_buy_ins", ["competition_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_pending_buy_ins_competition_id"), table_name="pending_buy_ins")
    op.drop_table("pending_buy_ins")
