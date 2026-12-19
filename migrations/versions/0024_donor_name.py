"""The donor's Discord name, for the website.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("donations", sa.Column("donor_name", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("donations", "donor_name")
