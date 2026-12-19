"""Track each signup's message in the competition admin channel.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("signups", sa.Column("admin_message_channel_id", sa.BigInteger(), nullable=True))
    op.add_column("signups", sa.Column("admin_message_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("signups", "admin_message_id")
    op.drop_column("signups", "admin_message_channel_id")
