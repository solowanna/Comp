"""Add the Combat Achievement tier to signups.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable: signups made before this have no tier. The form requires it from now on.
    op.add_column("signups", sa.Column("ca_tier", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("signups", "ca_tier")
