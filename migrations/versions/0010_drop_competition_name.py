"""Competitions no longer have a name.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("competitions", "name")


def downgrade() -> None:
    op.add_column(
        "competitions",
        sa.Column("name", sa.String(100), nullable=False, server_default="Competition"),
    )
    op.alter_column("competitions", "name", server_default=None)
