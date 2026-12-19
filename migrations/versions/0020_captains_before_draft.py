"""Captains are chosen on the signup; teams only exist once the draft starts.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "signups", sa.Column("captain_chosen_at", sa.DateTime(timezone=True), nullable=True)
    )
    # Until now choosing a captain made a team right away.
    op.execute(
        "UPDATE signups SET captain_chosen_at = now() "
        "WHERE id IN (SELECT captain_signup_id FROM teams)"
    )
    op.execute(
        "DELETE FROM teams WHERE competition_id IN "
        "(SELECT id FROM competitions WHERE draft_started_at IS NULL)"
    )


def downgrade() -> None:
    op.drop_column("signups", "captain_chosen_at")
