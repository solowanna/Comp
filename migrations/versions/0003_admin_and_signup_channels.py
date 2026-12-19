"""Competition admin channel, required public signup channel, tracked signup messages.

- guild_configs.host_signup_channel_id -> admin_channel_id
- guild_configs.signup_log_channel_id -> signup_channel_id, now required
  (existing servers without one fall back to their announcement channel)
- signups.message_channel_id / message_id: the signup's public message

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("guild_configs", "host_signup_channel_id", new_column_name="admin_channel_id")
    op.alter_column("guild_configs", "signup_log_channel_id", new_column_name="signup_channel_id")
    op.execute(
        "UPDATE guild_configs SET signup_channel_id = announcement_channel_id "
        "WHERE signup_channel_id IS NULL"
    )
    op.alter_column("guild_configs", "signup_channel_id", nullable=False)

    op.add_column("signups", sa.Column("message_channel_id", sa.BigInteger(), nullable=True))
    op.add_column("signups", sa.Column("message_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("signups", "message_id")
    op.drop_column("signups", "message_channel_id")

    op.alter_column("guild_configs", "signup_channel_id", nullable=True)
    op.alter_column("guild_configs", "signup_channel_id", new_column_name="signup_log_channel_id")
    op.alter_column("guild_configs", "admin_channel_id", new_column_name="host_signup_channel_id")
