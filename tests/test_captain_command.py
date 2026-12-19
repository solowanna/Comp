import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import discord
import pytest

from bot.cogs.captains import CaptainsCog, captain_choices, decode, matching
from bot.db.models import GivenCaptainRole, Signup
from bot.domain import CaptainPreference, InvalidInputError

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
    assert decode("id:3", PLAYERS) == 3
    assert decode("iron_man", PLAYERS) == 3
    for bad in ("iron", "", "id:", "id:99", "3"):
        with pytest.raises(InvalidInputError):
            decode(bad, PLAYERS)


def test_captain_choices_put_yes_first_then_maybe_then_no_then_captains():
    wishes = [CaptainPreference.NO, CaptainPreference.MAYBE, CaptainPreference.YES] * 2
    players = [
        Signup(id=i, osrs_username=f"P{i}", captain=wish, bought_in_at=datetime.now(UTC))
        for i, wish in enumerate(wishes, start=1)
    ]
    state = SimpleNamespace(
        started=False,
        available=players,
        captains=[[players[2]]],
        dropped_captains=[],
        partners={},
    )
    assert [c.name for c in captain_choices(state, "")] == [
        "P6 · wants to be captain",
        "P2 · maybe captain",
        "P5 · maybe captain",
        "P1",
        "P4",
        "P3 · captain, choose to remove",
    ]


def test_captain_choices_show_partner_and_unpaid_but_no_stats():
    a, b = (
        Signup(id=i, osrs_username=name, captain=CaptainPreference.NO, bought_in_at=paid)
        for i, name, paid in ((1, "Iron Man", datetime.now(UTC)), (2, "Zerker", None))
    )
    state = SimpleNamespace(
        started=False, available=[a, b], captains=[], dropped_captains=[], partners={2: a}
    )
    assert [c.name for c in captain_choices(state, "")] == [
        "Iron Man",
        "Zerker · with Iron Man · not bought in",
    ]


# --- The Captain role ---

ROLE = 77


class FakeGuild:
    """Members 1-4 are in the server; `roles` is who has the Captain role."""

    id = 5

    def __init__(self, *, manage_roles=True, has_role=()):
        self.roles = set(has_role)
        self.fetched = []
        permissions = SimpleNamespace(manage_roles=manage_roles)
        self.me = SimpleNamespace(guild_permissions=permissions, top_role=10)

    def get_role(self, role_id):
        return _Role(self) if role_id == ROLE else None

    async def fetch_member(self, user_id):
        self.fetched.append(user_id)
        if user_id > 4:
            raise discord.NotFound(SimpleNamespace(status=404, reason=""), "Unknown Member")
        return _Member(self, user_id)


class _Role:
    id = ROLE

    def __init__(self, guild):
        self.guild = guild

    def __ge__(self, top_role):
        return False


class _Member:
    def __init__(self, guild, user_id):
        self.guild, self.user_id = guild, user_id

    async def add_roles(self, role, *, reason):
        self.guild.roles.add(self.user_id)

    async def remove_roles(self, role, *, reason):
        self.guild.roles.discard(self.user_id)


class FakeSession:
    def __init__(self, given):
        self.given = given

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def add(self, row):
        self.given.append(row)

    async def delete(self, row):
        self.given.remove(row)

    async def commit(self):
        pass


@pytest.fixture
def sync(monkeypatch):
    """sync(guild, captains, given): runs the role update; given is changed in place."""

    def run(guild, captains, given, role_id=ROLE, times=1):
        async def config(session, guild_id):
            return SimpleNamespace(captain_role_id=role_id)

        async def wanted(session, guild_id):
            return set(captains)

        async def rows(session, guild_id):
            return list(given)

        monkeypatch.setattr("bot.cogs.captains.get_guild_config", config)
        monkeypatch.setattr("bot.services.captain_roles.captain_user_ids", wanted)
        monkeypatch.setattr("bot.services.captain_roles.given_roles", rows)
        bot = SimpleNamespace(
            settings=SimpleNamespace(guild_id=guild.id),
            get_guild=lambda _: guild,
            session=lambda: FakeSession(given),
        )

        async def go():
            cog = CaptainsCog(bot)
            return [await cog.sync_roles() for _ in range(times)][-1]

        return asyncio.run(go())

    return run


def _given(*user_ids):
    return [GivenCaptainRole(guild_id=5, discord_user_id=i, role_id=ROLE) for i in user_ids]


def test_captains_get_the_role_and_lose_it_when_they_no_longer_are(sync):
    guild, given = FakeGuild(has_role={1, 3}), _given(1)  # 3 got it from someone else.
    assert sync(guild, {2}, given) is None
    assert guild.roles == {2, 3}
    assert [g.discord_user_id for g in given] == [2]


def test_nothing_is_asked_from_discord_when_nothing_changed(sync):
    guild = FakeGuild(has_role={1})
    assert sync(guild, {1}, _given(1)) is None
    assert guild.fetched == []


def test_captains_outside_the_server_are_only_tried_once(sync):
    guild, given = FakeGuild(), []
    assert sync(guild, {1, 99}, given, times=3) is None
    assert sorted(guild.fetched) == [1, 99]
    assert guild.roles == {1}


def test_missing_permission_is_reported_and_nothing_is_forgotten(sync):
    guild, given = FakeGuild(manage_roles=False, has_role={1}), _given(1)
    assert "Manage Roles" in sync(guild, {2}, given)
    assert guild.roles == {1}
    assert [g.discord_user_id for g in given] == [1]


def test_without_a_captain_role_the_old_ones_are_taken_back(sync):
    guild, given = FakeGuild(has_role={1}), _given(1)
    assert sync(guild, {1}, given, role_id=None) is None
    assert (guild.roles, given) == (set(), [])
