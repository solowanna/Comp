"""The Captain role, and who the bot gave it to.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("guild_configs", sa.Column("captain_role_id", sa.BigInteger(), nullable=True))
    op.create_table(
        "given_captain_roles",
        sa.Column("guild_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("discord_user_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("role_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint(
            "guild_id", "discord_user_id", "role_id", name=op.f("pk_given_captain_roles")
        ),
    )


def downgrade() -> None:
    op.drop_table("given_captain_roles")
    op.drop_column("guild_configs", "captain_role_id")
