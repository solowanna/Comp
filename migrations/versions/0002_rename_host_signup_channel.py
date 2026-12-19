"""Rename guild_configs.host_channel_id to host_signup_channel_id.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("guild_configs", "host_channel_id", new_column_name="host_signup_channel_id")


def downgrade() -> None:
    op.alter_column("guild_configs", "host_signup_channel_id", new_column_name="host_channel_id")
