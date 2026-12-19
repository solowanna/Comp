"""Competitions have a name again (shown on the website and in announcements).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing competitions are called "Competition" until a Host edits them.
    op.add_column(
        "competitions",
        sa.Column("name", sa.String(50), nullable=False, server_default="Competition"),
    )
    op.alter_column("competitions", "name", server_default=None)


def downgrade() -> None:
    op.drop_column("competitions", "name")
