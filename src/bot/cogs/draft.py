"""/captain and /pick: the draft menus' choices, but typed, with autocomplete on RSN."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from bot.checks import host_denial, is_host
from bot.domain import CaptainPreference, InvalidInputError
from bot.draft_panel import (
    make_pick,
    pick_denial,
    player_option,
    rsn_names,
)
from bot.replies import reply
from bot.services import competitions as svc
from bot.services import draft as draft_svc
from bot.services.draft import DraftState

if TYPE_CHECKING:
    from bot.client import CompBot
    from bot.db.models import Signup

Choices = list[app_commands.Choice[str]]
_NO_COMPETITION = "There's no competition running or coming up."


def _key(name: str) -> str:
    return name.lower().replace("_", " ").replace("-", " ").strip()


def matching(players: list[Signup], typed: str) -> list[Signup]:
    """Players whose RSN contains what's typed; names starting with it first."""
    typed = _key(typed)
    found = [p for p in players if typed in _key(p.osrs_username)]
    return sorted(found, key=lambda p: not _key(p.osrs_username).startswith(typed))


def encode(state: DraftState, signup: Signup) -> str:
    """A choice's value. With `moves`, so a pick for a turn that's over is refused."""
    return f"{state.moves}:{signup.id}"


def decode(value: str, players: list[Signup], moves: int) -> tuple[int, int]:
    """(moves, signup id) of a choice, or of an RSN that was typed out in full."""
    first, _, second = value.partition(":")
    if first.isdecimal() and second.isdecimal():
        return int(first), int(second)
    for player in players:
        if _key(player.osrs_username) == _key(value):
            return moves, player.id
    raise InvalidInputError(f"`{value}` can't be chosen. Pick a name from the list.")


def _choices(state: DraftState, players: list[Signup], typed: str) -> Choices:
    result = []
    for player in matching(players, typed)[:25]:
        option = player_option(player, state.partners.get(player.id))
        name = f"{option.label} · {option.description}"[:100]
        result.append(app_commands.Choice(name=name, value=encode(state, player)))
    return result


_WISHES = {
    CaptainPreference.YES: (0, "wants to be captain"),
    CaptainPreference.MAYBE: (1, "maybe captain"),
    CaptainPreference.NO: (2, ""),
}


def captain_choices(state: DraftState, typed: str) -> Choices:
    """Who said yes first, then maybe, then no; the current captains last."""
    captains = {s.id for group in state.captains for s in group}

    def rank(signup: Signup) -> tuple[int, str]:
        return (
            (3, "captain, choose to remove") if signup.id in captains else _WISHES[signup.captain]
        )

    players = sorted(matching(_captain_candidates(state), typed), key=lambda s: rank(s)[0])
    result = []
    for player in players[:25]:
        option = player_option(player, state.partners.get(player.id), rank(player)[1], stats=False)
        name = " · ".join(filter(None, (option.label, option.description)))[:100]
        result.append(app_commands.Choice(name=name, value=encode(state, player)))
    return result


def _captain_candidates(state: DraftState) -> list[Signup]:
    """Everyone; before the start captains are still among the available players."""
    return [] if state.started else state.available


@app_commands.guild_only()
class DraftCog(commands.Cog):
    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    async def _state(self, interaction: discord.Interaction) -> DraftState | None:
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=datetime.now(UTC),
            )
            return await draft_svc.load_draft(session, competition.id) if competition else None

    @app_commands.command(
        name="captain", description="Hosts: choose a player as captain, or undo that."
    )
    @app_commands.describe(player="Type part of the RSN. Choosing a captain again removes them")
    @is_host()
    async def captain(self, interaction: discord.Interaction, player: str) -> None:
        if (state := await self._state(interaction)) is None:
            await reply(interaction, _NO_COMPETITION)
            return
        try:
            _, signup_id = decode(player, _captain_candidates(state), state.moves)
            async with self.bot.session() as session:
                await draft_svc.toggle_captain(
                    session, state.competition.id, signup_id, datetime.now(UTC)
                )
                await session.commit()
                state = await draft_svc.load_draft(session, state.competition.id)
        except InvalidInputError as exc:
            await reply(interaction, f"⚠️ {exc}")
            return
        names = next((rsn_names(g) for g in state.captains if signup_id in {s.id for s in g}), None)
        count = len(state.captains)
        total = f"{count} captain{'s' if count != 1 else ''} so far, partners not counted."
        if names is None:
            await reply(interaction, f"Not captain anymore. {total}")
        else:
            await reply(interaction, f"👑 Captain: **{names}**. {total}")

    @captain.autocomplete("player")
    async def _captain_autocomplete(self, interaction: discord.Interaction, typed: str) -> Choices:
        if await host_denial(interaction) or (state := await self._state(interaction)) is None:
            return []
        return captain_choices(state, typed)

    @app_commands.command(
        name="pick", description="Draft: pick players for the team whose turn it is."
    )
    @app_commands.describe(
        player="Type part of the RSN. A partner comes along automatically",
        player2="Second pick of this turn",
        player3="Third pick, only for a captain without a partner in their first turn",
    )
    async def pick(
        self,
        interaction: discord.Interaction,
        player: str,
        player2: str | None = None,
        player3: str | None = None,
    ) -> None:
        if (state := await self._state(interaction)) is None:
            await reply(interaction, _NO_COMPETITION)
            return
        if denial := await pick_denial(interaction, state):
            await reply(interaction, denial)
            return
        if not state.started:
            await reply(interaction, "The draft hasn't started yet.")
            return
        try:
            picks = [
                decode(value, state.choices, state.moves)
                for value in (player, player2, player3)
                if value
            ]
        except InvalidInputError as exc:
            await reply(interaction, f"⚠️ {exc}")
            return
        # The oldest list that was used decides whether the draft changed since.
        await make_pick(
            interaction,
            state.competition.id,
            [signup_id for _, signup_id in picks],
            min(moves for moves, _ in picks),
            menu=False,
        )

    @pick.autocomplete("player")
    @pick.autocomplete("player2")
    @pick.autocomplete("player3")
    async def _pick_autocomplete(self, interaction: discord.Interaction, typed: str) -> Choices:
        state = await self._state(interaction)
        # The same check as for picking: others shouldn't see who's still available.
        if state is None or await pick_denial(interaction, state):
            return []
        chosen = set()
        for name in ("player", "player2", "player3"):
            value = getattr(interaction.namespace, name, None)
            _, _, signup_id = (value or "").partition(":")
            if signup_id.isdecimal():
                chosen.add(int(signup_id))
        chosen |= {state.partners[i].id for i in chosen if i in state.partners}
        return _choices(state, [p for p in state.choices if p.id not in chosen], typed)
