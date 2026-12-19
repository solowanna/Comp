"""Secret draft links for captains.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("signups", sa.Column("captain_key", sa.String(length=64), nullable=True))
    op.create_index(op.f("ix_signups_captain_key"), "signups", ["captain_key"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_signups_captain_key"), table_name="signups")
    op.drop_column("signups", "captain_key")
