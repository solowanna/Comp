from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bot.db.models import Competition, Signup
from bot.domain import CaptainPreference, EhbRange
from bot.services.competitions import SignupCounts
from bot.services.donations import DonationTotals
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
        SignupCounts(
            active=2,
            bought_in=1,
            dropped=0,
            donations=DonationTotals(count=1, total_gp=50_000_000),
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
    assert "55M GP prize pool" in html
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
