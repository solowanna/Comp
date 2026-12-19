"""Donations recorded by Hosts; buy-ins paid by a donation; donors' public messages.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "donations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "competition_id",
            sa.Integer(),
            sa.ForeignKey("competitions.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("donor_discord_user_id", sa.BigInteger(), nullable=False),
        sa.Column("amount_gp", sa.BigInteger(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "goal",
                "prize_pool",
                "buy_ins",
                "captains",
                name="donation_kind",
                native_enum=False,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("goal", sa.String(100), nullable=True),
        sa.Column("spots", sa.Integer(), nullable=True),
        sa.Column("created_by_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(op.f("ix_donations_guild_id"), "donations", ["guild_id"])
    op.create_index(op.f("ix_donations_competition_id"), "donations", ["competition_id"])

    for table, column in (("signups", "bought_in_donation_id"), ("pending_buy_ins", "donation_id")):
        op.add_column(
            table,
            sa.Column(
                column,
                sa.Integer(),
                sa.ForeignKey("donations.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column])

    op.add_column(
        "competition_messages", sa.Column("discord_user_id", sa.BigInteger(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("competition_messages", "discord_user_id")
    for table, column in (("signups", "bought_in_donation_id"), ("pending_buy_ins", "donation_id")):
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
        op.drop_column(table, column)
    op.drop_index(op.f("ix_donations_competition_id"), table_name="donations")
    op.drop_index(op.f("ix_donations_guild_id"), table_name="donations")
    op.drop_table("donations")
