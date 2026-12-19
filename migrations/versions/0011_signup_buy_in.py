"""Track whether a signup has bought in (marked by a Host).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("signups", sa.Column("bought_in_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("signups", sa.Column("bought_in_by_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("signups", "bought_in_by_id")
    op.drop_column("signups", "bought_in_at")
