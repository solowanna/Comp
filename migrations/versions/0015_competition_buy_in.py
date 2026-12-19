"""Buy-in amount per competition (default 5M GP).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "competitions",
        sa.Column("buy_in_gp", sa.BigInteger(), server_default="5000000", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("competitions", "buy_in_gp")
