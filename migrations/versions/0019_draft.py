"""Teams and the draft.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("guild_configs", sa.Column("draft_channel_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "competitions", sa.Column("draft_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "competitions",
        sa.Column("captains_can_pick", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "teams",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "competition_id",
            sa.Integer(),
            sa.ForeignKey("competitions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "captain_signup_id",
            sa.Integer(),
            sa.ForeignKey("signups.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index(op.f("ix_teams_competition_id"), "teams", ["competition_id"])
    op.create_table(
        "team_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "team_id", sa.Integer(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "signup_id",
            sa.Integer(),
            sa.ForeignKey("signups.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("pick_number", sa.Integer(), nullable=True),
        sa.Column("added_by_id", sa.BigInteger(), nullable=False),
    )
    op.create_index(op.f("ix_team_members_team_id"), "team_members", ["team_id"])


def downgrade() -> None:
    op.drop_table("team_members")
    op.drop_table("teams")
    op.drop_column("competitions", "captains_can_pick")
    op.drop_column("competitions", "draft_started_at")
    op.drop_column("guild_configs", "draft_channel_id")
