import pytest

from bot.cogs.dev import parse_test_names
from bot.domain import CaptainPreference, InvalidInputError, normalize_osrs_username
from bot.fake_players import fake_user_id, random_players


def test_parse_test_names():
    assert parse_test_names(" Zezima, Woox ,, zezima,Iron  Man") == ["Zezima", "Woox", "Iron Man"]
    for bad in ("", " , ", "way too long name", ",".join(f"p{n}" for n in range(26))):
        with pytest.raises(InvalidInputError):
            parse_test_names(bad)


def test_fake_user_ids_are_stable_and_never_real():
    assert fake_user_id("Zezima") == fake_user_id("zezima") != fake_user_id("Woox")
    assert 0 < fake_user_id("Zezima") < 10**16


@pytest.mark.parametrize("count", [1, 2, 3, 7, 25, 100, 200])
def test_random_players_have_valid_unique_names(count):
    taken = {"iron zerk"}
    players = random_players(count, taken)
    names = [p.name for p in players]
    assert len({n.lower() for n in names} - {"iron zerk"}) == count
    assert [normalize_osrs_username(n) for n in names] == names
    assert all(p.partner != p.name for p in players)


def test_hundred_random_players_are_a_realistic_mix():
    players = random_players(100, set())
    captains = [p.captain for p in players]
    assert captains.count(CaptainPreference.YES) == 5
    assert captains.count(CaptainPreference.MAYBE) == 3
    assert sum(p.bought_in for p in players) == 85

    partner = {p.name: p.partner for p in players}
    mutual = [n for n, other in partner.items() if other and partner.get(other) == n]
    one_sided = [n for n, o in partner.items() if o in partner and partner[o] != n]
    not_signed_up = [n for n, o in partner.items() if o and o not in partner]
    assert (len(mutual), len(one_sided), len(not_signed_up)) == (30, 6, 2)
