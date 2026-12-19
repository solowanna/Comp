from datetime import UTC, datetime

import pytest

from bot.config import Settings
from bot.db.models import Competition
from bot.domain import (
    PUBLIC_KEY_ALPHABET,
    PUBLIC_KEY_LENGTH,
    DonationKind,
    InvalidInputError,
    compute_signups_close,
    format_gp,
    new_public_key,
    normalize_competition_name,
    normalize_osrs_username,
    parse_close_hours,
    parse_gp,
    parse_spots,
    parse_utc_datetime,
    validate_period,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2027-01-05 18:30", datetime(2027, 1, 5, 18, 30, tzinfo=UTC)),
        ("2027-01-05", datetime(2027, 1, 5, tzinfo=UTC)),
        ("  2027-01-05 00:00 ", datetime(2027, 1, 5, tzinfo=UTC)),
    ],
)
def test_parse_utc_datetime(raw, expected):
    assert parse_utc_datetime(raw) == expected


@pytest.mark.parametrize("raw", ["05-01-2027", "tomorrow", "2027-13-01", ""])
def test_parse_utc_datetime_rejects_bad_input(raw):
    with pytest.raises(InvalidInputError):
        parse_utc_datetime(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Zezima", "Zezima"), ("  Iron  Man_1 ", "Iron Man_1"), ("a-b", "a-b")],
)
def test_normalize_osrs_username(raw, expected):
    assert normalize_osrs_username(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "thirteenchars", "bad!name"])
def test_normalize_osrs_username_rejects_invalid(raw):
    with pytest.raises(InvalidInputError):
        normalize_osrs_username(raw)


def test_settings_from_env(monkeypatch):
    env = {
        "DISCORD_TOKEN": "x",
        "GUILD_ID": "1",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p@ss",
        "POSTGRES_DB": "d",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    settings = Settings()
    assert settings.guild_id == 1
    assert settings.database_url.password == "p@ss"


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
START = datetime(2027, 1, 8, tzinfo=UTC)
END = datetime(2027, 1, 22, tzinfo=UTC)
DRAFT = datetime(2027, 1, 5, 20, 0, tzinfo=UTC)


def test_validate_period_accepts_valid_dates():
    validate_period(starts_at=START, ends_at=END, draft_at=DRAFT)
    validate_period(starts_at=START, ends_at=END)  # draft not set yet


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"starts_at": START, "ends_at": START}, "end date"),
        ({"starts_at": DRAFT, "ends_at": END, "draft_at": DRAFT}, "draft"),
    ],
)
def test_validate_period_rejects_invalid(kwargs, message):
    with pytest.raises(InvalidInputError, match=message):
        validate_period(**kwargs)


def _close(**overrides):
    args = {"draft_at": DRAFT, "signup_close_hours": 3, "starts_at": START, "now": NOW}
    return compute_signups_close(**(args | overrides))


def test_compute_signups_close():
    assert _close(signup_close_hours=5) == datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
    assert _close(signup_close_hours=0) == DRAFT


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"draft_at": START}, "draft must be before"),
        ({"draft_at": datetime(2027, 1, 1, 14, 0, tzinfo=UTC)}, "already in the past"),
        ({"signup_close_hours": -1}, "between 0 and"),
        ({"signup_close_hours": 169}, "between 0 and"),
    ],
)
def test_compute_signups_close_rejects_invalid(overrides, message):
    with pytest.raises(InvalidInputError, match=message):
        _close(**overrides)


@pytest.mark.parametrize(("raw", "expected"), [("3", 3), (" 0 ", 0), ("168", 168)])
def test_parse_close_hours(raw, expected):
    assert parse_close_hours(raw) == expected


@pytest.mark.parametrize("raw", ["", "-1", "2.5", "abc", "169"])
def test_parse_close_hours_rejects_invalid(raw):
    with pytest.raises(InvalidInputError):
        parse_close_hours(raw)


def test_signup_deadline_falls_back_to_start_until_draft_is_set():
    competition = Competition(starts_at=START, ends_at=END)
    assert competition.signup_deadline == START
    assert competition.signup_close_hours is None

    competition.draft_at = DRAFT
    competition.signups_close_at = _close(signup_close_hours=4)
    assert competition.signup_deadline == datetime(2027, 1, 5, 16, 0, tzinfo=UTC)
    assert competition.signup_close_hours == 4


def test_combat_achievement_tiers_in_order_with_labels():
    from bot.domain import CombatAchievementTier

    assert [t.label for t in CombatAchievementTier] == [
        "Easy",
        "Medium",
        "Hard",
        "Elite",
        "Master",
        "Grandmaster",
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("50m", 50_000_000),
        ("1.5b", 1_500_000_000),
        ("500K", 500_000),
        ("250000", 250_000),
        ("1,000,000", 1_000_000),
        (" 2.25m gp ", 2_250_000),
    ],
)
def test_parse_gp(raw, expected):
    assert parse_gp(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "5x", "-5m", "0", "0m", "1.2.3m"])
def test_parse_gp_rejects(raw):
    with pytest.raises(InvalidInputError):
        parse_gp(raw)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (50_000_000, "50M GP"),
        (1_500_000, "1.5M GP"),
        (2_000_000_000, "2B GP"),
        (500_000, "500K GP"),
        (999, "999 GP"),
        (1_234_567, "1.23M GP"),
    ],
)
def test_format_gp(amount, expected):
    assert format_gp(amount) == expected


def test_parse_spots():
    assert parse_spots(" 5 ") == 5
    for bad in ("0", "abc", "1.5", "101"):
        with pytest.raises(InvalidInputError):
            parse_spots(bad)


def test_donation_kinds_that_buy_in():
    assert [k for k in DonationKind if k.buys_in] == [DonationKind.BUY_INS, DonationKind.CAPTAINS]


def test_gp_input_round_trips():
    from bot.domain import gp_input

    for amount in (5_000_000, 1_500_000, 250_000, 2_000_000_000):
        assert parse_gp(gp_input(amount)) == amount
    assert gp_input(5_000_000) == "5m"


def test_new_public_key():
    keys = {new_public_key() for _ in range(1000)}
    assert len(keys) == 1000
    assert all(len(key) == PUBLIC_KEY_LENGTH for key in keys)
    assert set("".join(keys)) <= set(PUBLIC_KEY_ALPHABET)


def test_normalize_competition_name():
    assert normalize_competition_name("  Winter   Bingo ") == "Winter Bingo"
    for bad in ("", "   ", "x" * 51):
        with pytest.raises(InvalidInputError):
            normalize_competition_name(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://comp.example.com/", "https://comp.example.com/c/dpqsj88g"),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000/c/dpqsj88g"),
        ("", None),
    ],
)
def test_competition_url(raw, expected):
    settings = Settings(
        discord_token="x",
        guild_id=1,
        postgres_user="u",
        postgres_password="p",
        postgres_db="d",
        website_url=raw,
    )
    assert settings.competition_url("dpqsj88g") == expected


def test_website_url_needs_a_scheme():
    with pytest.raises(ValueError, match="WEBSITE_URL must start with"):
        Settings(
            discord_token="x",
            guild_id=1,
            postgres_user="u",
            postgres_password="p",
            postgres_db="d",
            website_url="comp.example.com",
        )
