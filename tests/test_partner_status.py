from datetime import UTC, datetime

import pytest

from bot.cogs.signup import partner_status
from bot.db.models import Signup

ME, PARTNER, OTHER = 1, 2, 3


def _partner(names=None, dropped=False) -> Signup:
    return Signup(
        discord_user_id=PARTNER,
        partner_discord_user_id=names,
        dropped_out_at=datetime.now(UTC) if dropped else None,
    )


@pytest.mark.parametrize(
    ("partner", "expected"),
    [
        (None, "⏳ Not signed up"),
        (_partner(names=ME, dropped=True), "⏳ Not signed up"),
        (_partner(names=ME), "✅ You named each other"),
        (_partner(), "⏳ They haven't named you yet"),
        (_partner(names=OTHER), "⚠️ They chose someone else"),
    ],
)
def test_player_sees_whether_their_partner_counts(partner, expected):
    me = Signup(discord_user_id=ME, partner_discord_user_id=PARTNER)
    assert partner_status(me, partner, signups_open=True).startswith(expected)


def test_choosing_someone_else_is_only_suggested_while_signups_are_open():
    me = Signup(discord_user_id=ME, partner_discord_user_id=PARTNER)
    partner = _partner(names=OTHER)
    assert "Edit" in partner_status(me, partner, signups_open=True)
    assert "Edit" not in partner_status(me, partner, signups_open=False)
