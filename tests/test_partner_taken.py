from datetime import UTC, datetime

import pytest

from bot.db.models import Signup
from bot.services.competitions import has_other_partner

ME, OTHER = 1, 2


@pytest.mark.parametrize(
    ("their_partner", "dropped", "taken"),
    [(None, False, False), (ME, False, False), (OTHER, False, True), (OTHER, True, False)],
)
def test_partner_is_taken_only_if_they_named_someone_else(their_partner, dropped, taken):
    partner = Signup(
        partner_discord_user_id=their_partner,
        dropped_out_at=datetime.now(UTC) if dropped else None,
    )
    assert has_other_partner(partner, ME) is taken


def test_partner_who_is_not_signed_up_is_free():
    assert not has_other_partner(None, ME)
