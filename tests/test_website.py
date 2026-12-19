from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bot.db.models import Competition, Donation, Signup
from bot.domain import CaptainPreference, DonationKind, EhbRange
from bot.services.competitions import SignupCounts
from bot.services.donations import DonationTotals, SpotUse
from website import app as website_app
from website.pages import CompetitionSummary, build_competition_page, load_competition_page, status

NOW = datetime(2027, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def _competition(**overrides) -> Competition:
    values = {
        "public_key": "dpqsj88g",
        "name": "Winter Bingo",
        "starts_at": NOW + 5 * DAY,
        "ends_at": NOW + 9 * DAY,
        "buy_in_gp": 5_000_000,
    }
    return Competition(**(values | overrides))


def _signup(name: str, *, bought_in: bool) -> Signup:
    return Signup(
        osrs_username=name,
        discord_user_id=111222333444,
        partner_discord_user_id=555666777888,
        captain=CaptainPreference.MAYBE,
        ehb_range=EhbRange.R8_10,
        bought_in_at=NOW if bought_in else None,
    )


def _donation(number, kind, amount, *, donor, name=None, goal=None, spots=None) -> Donation:
    return Donation(
        id=number,
        kind=kind,
        amount_gp=amount,
        donor_discord_user_id=donor,
        donor_name=name,
        goal=goal,
        spots=spots,
    )


@pytest.fixture
def client():
    website_app.app.dependency_overrides = {
        website_app.get_session: lambda: None,
        website_app.get_guild_id: lambda: 1,
    }
    yield TestClient(website_app.app)
    website_app.app.dependency_overrides = {}


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (NOW, "Signups open"),
        (NOW + 3 * DAY, "Signups closed"),
        (NOW + 5 * DAY, "Running now"),
        (NOW + 9 * DAY, "Ended"),
    ],
)
def test_status(now, expected):
    competition = _competition(draft_at=NOW + 4 * DAY, signups_close_at=NOW + 3 * DAY)
    assert status(competition, now) == expected


def test_competition_page_shows_players_but_no_private_answers(client, monkeypatch):
    page = build_competition_page(
        _competition(),
        [_signup("Zezima", bought_in=True), _signup("<b>x</b>", bought_in=False)],
        [],
        {},
        SignupCounts(
            active=2,
            bought_in=1,
            dropped=0,
            donations=DonationTotals(count=2, total_gp=50_000_000),
            prize_pool_gp=55_000_000,
        ),
        NOW,
    )
    assert page.bought_in == ["Zezima"]

    async def load(*args, **kwargs):
        return page

    monkeypatch.setattr(website_app, "load_competition_page", load)
    response = client.get("/c/dpqsj88g")
    assert response.status_code == 200
    html = response.text
    assert "<h1>Winter Bingo</h1>" in html
    assert '<p class="amount gp-large">55M GP</p>' in html
    assert "Bought in (1)" in html
    assert "not bought in yet (1)" in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    for private in ("111222333444", "555666777888", "8-10", "maybe"):
        assert private not in html


def test_home_links_to_competitions(client, monkeypatch):
    async def load(*args, **kwargs):
        return [CompetitionSummary.of(_competition(), NOW)]

    monkeypatch.setattr(website_app, "load_competitions", load)
    html = client.get("/").text
    assert 'href="/c/dpqsj88g"' in html
    assert "Winter Bingo" in html
    assert "Signups open" in html
    # local-times.js turns these into the visitor's own time zone.
    assert '<time datetime="2027-01-06T00:00:00+00:00">' in html


def test_unknown_page_is_404(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert "Page not found" in response.text


async def _load_bad_key():
    # No session: a key with characters that keys never have must not reach the database.
    return await load_competition_page(None, guild_id=1, key="a\x00b", now=NOW)


def test_malformed_key_is_not_looked_up():
    import asyncio

    assert asyncio.run(_load_bad_key()) is None


def test_donations_by_type_with_donor_and_used_spots(client, monkeypatch):
    zezima, iron, gone = (_signup(n, bought_in=True) for n in ("Zezima", "Iron <b>", "Gone"))
    iron.discord_user_id = 2
    gone.dropped_out_at = NOW
    page = build_competition_page(
        _competition(),
        [zezima, iron],
        [
            _donation(1, DonationKind.CAPTAINS, 5_000_000, donor=98765432101, spots=1),
            _donation(2, DonationKind.BUY_INS, 25_000_000, donor=2, name="Discord Dave", spots=5),
            _donation(3, DonationKind.PRIZE_POOL, 1_000_000, donor=98765432101, name="Bob"),
            _donation(4, DonationKind.PRIZE_POOL, 9_000_000, donor=2, name="Iron <b>"),
            _donation(5, DonationKind.GOAL, 45_000_000, donor=2, goal="<i>MVP</i>"),
        ],
        {2: SpotUse(signups=[zezima, gone], pending=1)},
        SignupCounts(active=2, bought_in=2, dropped=1, donations=DonationTotals(5, 85_000_000)),
        NOW,
    )
    assert [(g.title, [d.amount for d in g.donations]) for g in page.donations] == [
        ("Prizes for a goal", ["45M GP"]),
        ("Prize pool", ["9M GP", "1M GP"]),
        ("Buy-ins for players", ["25M GP"]),
        ("Buy-ins for captains", ["5M GP"]),
    ]

    async def load(*args, **kwargs):
        return page

    monkeypatch.setattr(website_app, "load_competition_page", load)
    html = client.get("/c/dpqsj88g").text
    for shown in (
        "&lt;i&gt;MVP&lt;/i&gt;",
        "From Iron &lt;b&gt;</p>",
        "From Bob on Discord</p>",
        "Paid for Zezima, 1 not signed up yet, 1 dropped out</p>",
        "2 of 5 left",
        "Not used yet",
        "1 of 1 left",
    ):
        assert shown in html
    for private in ("98765432101", "Gone", "Discord Dave", "<i>MVP"):
        assert private not in html
