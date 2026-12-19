import pytest

from bot.cogs.draft import decode, matching
from bot.db.models import Signup
from bot.domain import InvalidInputError

PLAYERS = [
    Signup(id=i, osrs_username=name)
    for i, name in enumerate(["Dark Zerk", "Zerk_Lord", "Iron Man", "zerker"], start=1)
]


def test_matching_finds_parts_of_names_best_first():
    assert [p.osrs_username for p in matching(PLAYERS, "zerk")] == [
        "Zerk_Lord",
        "zerker",
        "Dark Zerk",
    ]
    assert [p.osrs_username for p in matching(PLAYERS, "zerk l")] == ["Zerk_Lord"]
    assert matching(PLAYERS, "") == PLAYERS
    assert matching(PLAYERS, "nobody") == []


def test_decode_takes_a_choice_or_a_full_name():
    assert decode("12:3", PLAYERS, moves=14) == (12, 3)  # Keeps the old `moves`: refused later.
    assert decode("iron_man", PLAYERS, moves=14) == (14, 3)
    for bad in ("iron", "", "1:", ":2"):
        with pytest.raises(InvalidInputError):
            decode(bad, PLAYERS, moves=14)
