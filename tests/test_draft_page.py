import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bot.db.models import Competition, Signup
from bot.domain import DRAFT_KEY_RE, CaptainPreference, EhbRange, InvalidInputError, new_draft_key
from bot.services.draft import DraftState, DraftTeam, get_competition_id_by_draft_key, set_captain
from website import app as website_app
from website.draft_page import (
    build_captain_controls,
    build_draft_controls,
    build_draft_page,
    run_action,
    run_captain_action,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)
SECRET = "s" * 43


def _signup(number: int, name: str) -> Signup:
    return Signup(
        id=number,
        osrs_username=name,
        discord_user_id=111222333444 + number,
        captain=CaptainPreference.MAYBE,
        ehb_range=EhbRange.R8_10,
    )


def _state(*, started: bool = True) -> DraftState:
    names = ["Cap A", "Cap B", "<b>x</b>", "Duo1", "Duo2", "Solo", "P7", "P8"]
    a, b, c, d, e, *rest = (_signup(i, name) for i, name in enumerate(names, start=1))
    teams = [
        DraftTeam(id=1, number=1, chosen=a, captains=[a], players=[a, c]),
        DraftTeam(id=2, number=2, chosen=b, captains=[b], players=[b]),
    ]
    return DraftState(
        competition=Competition(
            id=1,
            public_key="dpqsj88g",
            name="Winter Bingo",
            draft_key=SECRET,
            draft_started_at=NOW if started else None,
        ),
        captains=[[a], [b]],
        dropped_captains=[],
        teams=teams if started else [],
        available=[d, e, *rest] if started else [a, b, c, d, e, *rest],
        partners={d.id: e, e.id: d},
        one_sided=[],
        waiting=[],
        moves=3 if started else 0,
        last_pick=[c] if started else [],
        last_team=teams[0] if started else None,
        last_number=1 if started else 0,
    )


@pytest.fixture
def client():
    website_app.app.dependency_overrides = {
        website_app.get_session: lambda: None,
        website_app.get_write_session: lambda: None,
        website_app.get_guild_id: lambda: 1,
    }
    website_app.app.state.draft_cache = {}
    yield TestClient(website_app.app)
    website_app.app.dependency_overrides = {}


def test_public_page_shows_names_only_and_never_the_secret(client, monkeypatch):
    async def load(*args, **kwargs):
        return build_draft_page(_state())

    monkeypatch.setattr(website_app, "load_draft_page", load)
    html = client.get("/c/dpqsj88g/draft").text
    for shown in (
        "Team 1",
        "Team 2",
        "Cap A",
        "&lt;b&gt;x&lt;/b&gt;",
        "Still to be picked (5)",
        "Solo",
    ):
        assert shown in html
    assert "<strong>&lt;b&gt;x&lt;/b&gt;</strong> to Team 1" in html  # The last pick.
    for private in ("111222333", "8-10", "maybe", "not bought in", SECRET, "<form", "<b>x"):
        assert private not in html


def test_public_page_says_nothing_about_captains_before_the_start():
    page = build_draft_page(_state(started=False))
    assert not page.started
    assert not page.complete
    assert (page.teams, page.left) == ([], [])


def test_controls_show_names_only_and_refuse_bad_actions(client, monkeypatch):
    async def competition_id(*args, **kwargs):
        return 1

    async def load(*args, **kwargs):
        return build_draft_controls(_state(), NOW)

    class Session:
        async def rollback(self):
            pass

    monkeypatch.setattr(website_app, "get_competition_id_by_draft_key", competition_id)
    monkeypatch.setattr(website_app, "load_draft_controls", load)
    website_app.app.dependency_overrides[website_app.get_write_session] = Session
    response = client.get(f"/draft/{SECRET}")
    assert 'name="moves" value="3"' in response.text
    assert '<span class="name">Duo1</span> <span class="name">Duo2</span>' in response.text
    for private in ("EHB", "8-10", "not bought in"):
        assert private not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"

    # A refused action shows why.
    refused = client.post(f"/draft/{SECRET}", content="action=nonsense")
    assert refused.status_code == 409
    assert "Reload the page and try again" in refused.text
    assert client.post(f"/draft/{SECRET}", content="x" * 10_001).status_code == 413


def test_wrong_secret_is_404_without_asking_the_database(client):
    # The session is None: a lookup would fail.
    for key in ("x", "dpqsj88g", "s" * 42, "s" * 42 + "!"):
        assert client.get(f"/draft/{key}").status_code == 404
        assert client.post(f"/draft/{key}", content="action=reset").status_code == 404
    assert asyncio.run(get_competition_id_by_draft_key(None, guild_id=1, key="a\x00")) is None


def test_draft_keys_are_long_and_random():
    keys = {new_draft_key() for _ in range(100)}
    assert len(keys) == 100
    assert all(DRAFT_KEY_RE.fullmatch(key) for key in keys)


@pytest.mark.parametrize(
    "body",
    [b"", b"action=pick&player=abc", b"action=pick&player=99999999999", b"\xff", b"action=link"],
)
def test_malformed_forms_are_refused(body):
    with pytest.raises(InvalidInputError):
        asyncio.run(run_action(None, 1, body, now=NOW))


@pytest.mark.parametrize("kind", ["draft", "captain"])
def test_secret_is_kept_out_of_the_access_log(kind):
    args = ("1.2.3.4:5", "GET", f"/{kind}/{SECRET}?a=1", "1.1", 200)
    record = logging.LogRecord("uvicorn.access", 20, "", 0, '%s "%s %s %s" %d', args, None)
    website_app.HideDraftKeys().filter(record)
    assert record.getMessage() == f'1.2.3.4:5 "GET /{kind}/<hidden>?a=1 1.1" 200'


def test_partners_come_first_then_solo_players_in_alphabetical_order():
    state = _state()
    names = ["zed", "Yew", "Bob", "Zulu", "amy"]  # zed and Yew are partners.
    for signup, name in zip(state.available, names, strict=True):
        signup.osrs_username = name
    assert build_draft_page(state).left == [["Yew", "zed"], ["amy"], ["Bob"], ["Zulu"]]
    choices = [c.names for c in build_draft_controls(state, NOW).choices]
    assert choices == [["Yew", "zed"], ["amy"], ["Bob"], ["Zulu"]]


def test_captains_can_only_choose_on_their_own_turn():
    state = _state()  # Team 1 (signup 1) is picking; signup 2 is captain of team 2.
    picking, waiting = (build_captain_controls(state, i) for i in (1, 2))
    assert (picking.team, bool(picking.choices)) == ("Team 1", True)
    assert (waiting.team, waiting.choices) == ("Team 2", [])
    assert build_captain_controls(state, 6) is None  # Not a captain.

    before = build_captain_controls(_state(started=False), 2)
    assert (before.team, before.captains, before.choices) == (None, ["Cap B"], [])


@pytest.mark.parametrize("action", ["start", "undo", "reset", "link", ""])
def test_captains_can_do_nothing_but_pick(action):
    body = f"action={action}&moves=3&player=6".encode()
    with pytest.raises(InvalidInputError, match="Only a Host"):
        asyncio.run(run_captain_action(None, 1, 1, body))


def test_wrong_captain_link_is_404(client):
    for key in ("x", "s" * 42):
        assert client.get(f"/captain/{key}").status_code == 404
        assert client.post(f"/captain/{key}", content="action=pick").status_code == 404


def test_draft_cant_start_without_a_date(monkeypatch):
    async def lock(session, competition_id):
        return _state(started=False)

    monkeypatch.setattr("bot.services.draft._lock_setup", lock)
    with pytest.raises(InvalidInputError, match="Set the draft date"):
        asyncio.run(run_action(None, 1, b"action=start", now=NOW))


def test_choosing_a_captain_twice_changes_nothing(monkeypatch):
    state = _state(started=False)

    class Session:
        async def flush(self):
            pass

    async def lock(session, competition_id):
        return state

    monkeypatch.setattr("bot.services.draft._lock_setup", lock)

    def act(captain, signup):
        asyncio.run(set_captain(Session(), 1, signup.id, captain=captain, now=NOW))

    solo, captain = state.available[5], state.captains[0][0]
    captain.captain_chosen_at, captain.captain_key = NOW, SECRET
    act(True, captain)  # Already captain.
    assert captain.captain_chosen_at == NOW
    act(False, solo)  # Isn't captain.
    act(True, solo)
    assert solo.captain_chosen_at == NOW
    act(False, captain)
    assert (captain.captain_chosen_at, captain.captain_key) == (None, None)


def test_draft_cant_start_while_signups_are_open(monkeypatch):
    state = _state(started=False)
    competition = state.competition
    competition.draft_at = NOW + timedelta(hours=3)
    competition.signups_close_at = NOW + timedelta(hours=1)

    async def lock(session, competition_id):
        return state

    monkeypatch.setattr("bot.services.draft._lock_setup", lock)
    with pytest.raises(InvalidInputError, match="Signups are still open"):
        asyncio.run(run_action(None, 1, b"action=start", now=NOW))
    assert build_draft_controls(state, NOW).signups_close_at == competition.signups_close_at
    assert build_draft_controls(state, competition.signups_close_at).signups_close_at is None
