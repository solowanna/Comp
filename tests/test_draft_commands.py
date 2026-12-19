from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from bot.cogs.draft import captain_choices, decode, matching
from bot.db.models import Signup
from bot.domain import CaptainPreference, EhbRange, InvalidInputError
from bot.draft_panel import player_option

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


def test_captain_choices_leave_out_ehb_and_ca_tier():
    a, b = (
        Signup(id=i, osrs_username=name, ehb_range=list(EhbRange)[0], bought_in_at=paid)
        for i, name, paid in ((1, "Iron Man", datetime.now(UTC)), (2, "Zerker", None))
    )
    assert player_option(a, None, stats=False).description is None
    assert player_option(b, a, stats=False).description == "with Iron Man · not bought in"
    assert "EHB" in player_option(a, None).description


def test_captain_choices_put_yes_first_then_maybe_then_no_then_captains():
    wishes = [CaptainPreference.NO, CaptainPreference.MAYBE, CaptainPreference.YES] * 2
    players = [
        Signup(id=i, osrs_username=f"P{i}", captain=wish, bought_in_at=datetime.now(UTC))
        for i, wish in enumerate(wishes, start=1)
    ]
    state = SimpleNamespace(
        started=False, available=players, captains=[[players[2]]], partners={}, moves=0
    )
    assert [c.name for c in captain_choices(state, "")] == [
        "P6 · wants to be captain",
        "P2 · maybe captain",
        "P5 · maybe captain",
        "P1",
        "P4",
        "P3 · captain, choose to remove",
    ]
