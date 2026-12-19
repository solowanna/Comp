"""Public key per competition, for website URLs.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-19
"""

import secrets
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Copied from bot.domain, so this migration keeps working if that changes.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"


def upgrade() -> None:
    op.add_column("competitions", sa.Column("public_key", sa.String(16), nullable=True))
    # Existing competitions get a key too.
    competitions = sa.table("competitions", sa.column("id"), sa.column("public_key"))
    conn = op.get_bind()
    for competition_id in conn.scalars(sa.select(competitions.c.id)).all():
        key = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        conn.execute(
            competitions.update().where(competitions.c.id == competition_id).values(public_key=key)
        )
    op.alter_column("competitions", "public_key", nullable=False)
    op.create_index(op.f("ix_competitions_public_key"), "competitions", ["public_key"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_competitions_public_key"), table_name="competitions")
    op.drop_column("competitions", "public_key")
