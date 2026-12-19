from datetime import UTC, datetime, timedelta

from bot.db.models import Signup
from bot.services.draft import captain_groups
from bot.signup_list import is_captain

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _signup(number, partner=None, chosen=None, dropped=False):
    return Signup(
        id=number,
        discord_user_id=100 + number,
        partner_discord_user_id=100 + partner if partner else None,
        captain_chosen_at=NOW + timedelta(hours=chosen) if chosen is not None else None,
        dropped_out_at=NOW if dropped else None,
    )


def _ids(active, partners):
    return [[s.id for s in group] for group in captain_groups(active, partners)]


def test_captains_are_grouped_with_their_partner_in_the_order_chosen():
    a, b, c, d = _signup(1, 2, chosen=5), _signup(2, 1), _signup(3, chosen=1), _signup(4)
    assert _ids([a, b, c, d], {1: b, 2: a}) == [[3], [1, 2]]


def test_two_chosen_captains_who_are_partners_share_a_team():
    a, b = _signup(1, 2, chosen=1), _signup(2, 1, chosen=2)
    assert _ids([a, b], {1: b, 2: a}) == [[1, 2]]


def test_is_captain_includes_the_partner_only_if_both_named_each_other():
    a, b, c = _signup(1, 2, chosen=1), _signup(2, 1), _signup(3, 1)
    active = {s.discord_user_id: s for s in (a, b, c)}
    assert [is_captain(s, active) for s in (a, b, c)] == [True, True, False]
    assert not is_captain(_signup(4, chosen=1, dropped=True), active)
