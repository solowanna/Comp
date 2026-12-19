"""/captain: choose captains by typing, with autocomplete on RSN. They get the Captain role.

The draft itself is on the website (src/website/draft_page.py), which has no access to Discord.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord.utils import escape_markdown

from bot.checks import host_denial, is_host
from bot.db.models import GivenCaptainRole
from bot.domain import CaptainPreference, InvalidInputError
from bot.replies import defer_reply, reply
from bot.services import captain_roles
from bot.services import competitions as svc
from bot.services import draft as draft_svc
from bot.services.draft import DraftState
from bot.services.guild_config import get_guild_config

if TYPE_CHECKING:
    from bot.client import CompBot
    from bot.db.models import Signup

log = logging.getLogger(__name__)

Choices = list[app_commands.Choice[str]]
_NO_COMPETITION = "There's no competition running or coming up."


def _key(name: str) -> str:
    return name.lower().replace("_", " ").replace("-", " ").strip()


def matching(players: list[Signup], typed: str) -> list[Signup]:
    """Players whose RSN contains what's typed; names starting with it first."""
    typed = _key(typed)
    found = [p for p in players if typed in _key(p.osrs_username)]
    return sorted(found, key=lambda p: not _key(p.osrs_username).startswith(typed))


def decode(value: str, players: list[Signup]) -> int:
    """The signup id of a choice (its value), or of an RSN that was typed out in full."""
    for player in players:
        if value == f"id:{player.id}" or _key(player.osrs_username) == _key(value):
            return player.id
    raise InvalidInputError("That player can't be chosen. Pick a name from the list.")


def role_problem(role: discord.Role) -> str | None:
    """Why the bot can't give this role, or None if it can."""
    me = role.guild.me
    if not me.guild_permissions.manage_roles:
        return "I can't give the Captain role: I need the **Manage Roles** permission."
    if role >= me.top_role:
        return (
            "I can't give the Captain role: drag my own role above it in Server Settings → Roles."
        )
    return None


_WISHES = {
    CaptainPreference.YES: (0, "wants to be captain"),
    CaptainPreference.MAYBE: (1, "maybe captain"),
    CaptainPreference.NO: (2, ""),
}


def captain_choices(state: DraftState, typed: str) -> Choices:
    """Who said yes first, then maybe, then no; the current captains last."""
    captains = _captain_ids(state)

    def rank(signup: Signup) -> tuple[int, str]:
        return (
            (3, "captain, choose to remove") if signup.id in captains else _WISHES[signup.captain]
        )

    players = sorted(matching(_captain_candidates(state), typed), key=lambda s: rank(s)[0])
    result = []
    for player in players[:25]:
        partner = state.partners.get(player.id)
        parts = [
            player.osrs_username,
            rank(player)[1],
            f"with {partner.osrs_username}" if partner else "",
            "not bought in" if player.bought_in_at is None else "",
        ]
        name = " · ".join(filter(None, parts))[:100]
        result.append(app_commands.Choice(name=name, value=f"id:{player.id}"))
    return result


def _captain_candidates(state: DraftState) -> list[Signup]:
    """Everyone, and captains who dropped out so they can be removed; before the start
    captains are still among the available players."""
    return [] if state.started else [*state.available, *state.dropped_captains]


def _captain_ids(state: DraftState) -> set[int]:
    return {s.id for group in [*state.captains, state.dropped_captains] for s in group}


@app_commands.guild_only()
class CaptainsCog(commands.Cog):
    def __init__(self, bot: CompBot) -> None:
        self.bot = bot
        self._role_lock = asyncio.Lock()
        self._not_members: set[int] = set()  # Don't ask Discord for them every minute.
        self._last_problem: str | None = None  # Logged once, not every minute.

    async def cog_load(self) -> None:
        self.update_roles.start()

    async def cog_unload(self) -> None:
        self.update_roles.cancel()

    @tasks.loop(minutes=1)
    async def update_roles(self) -> None:
        """Captains also change without /captain: they drop out, partners change or get linked
        on the website, the competition is deleted."""
        try:
            problem = await self.sync_roles()
        except Exception:  # An unhandled error would stop the loop for good.
            log.exception("Couldn't update the Captain role")
            return
        if problem and problem != self._last_problem:
            log.warning("Captain role: %s", problem)
        self._last_problem = problem

    @update_roles.before_loop
    async def _wait_for_discord(self) -> None:
        await self.bot.wait_until_ready()

    async def sync_roles(self, *, retry: bool = False) -> str | None:
        """Give the Captain role to the captains and take it from who isn't one anymore (only
        if the bot gave it). Returns what went wrong, for a Host. retry: also try people again
        who weren't in the server last time."""
        guild = self.bot.get_guild(self.bot.settings.guild_id)
        if guild is None:
            return None
        if retry:
            self._not_members.clear()
        async with self._role_lock, self.bot.session() as session:
            config = await get_guild_config(session, guild.id)
            role_id = config.captain_role_id if config else None
            captains = await captain_roles.captain_user_ids(session, guild.id) if role_id else set()
            given = await captain_roles.given_roles(session, guild.id)
            has = {g.discord_user_id for g in given if g.role_id == role_id}
            problems = []

            for row in given:
                if row.role_id == role_id and row.discord_user_id in captains:
                    continue
                role = guild.get_role(row.role_id)
                if role is not None:
                    if problem := role_problem(role):
                        problems.append(problem)
                        continue
                    try:
                        member = await guild.fetch_member(row.discord_user_id)
                        await member.remove_roles(role, reason="Not captain anymore")
                    except discord.NotFound:
                        pass  # Left the server: the role is gone too.
                    except discord.HTTPException as exc:
                        log.warning("Can't take the Captain role: %s", exc)
                        problems.append("I couldn't take the Captain role from someone.")
                        continue
                await session.delete(row)
                await session.commit()  # One by one: what's done in Discord is always stored.

            to_give = captains - has - self._not_members
            role = guild.get_role(role_id) if role_id else None
            if to_give and role is None:
                problems.append("The Captain role no longer exists. Choose another with `/init`.")
            elif to_give and (problem := role_problem(role)):
                problems.append(problem)
            elif to_give:
                for user_id in to_give:
                    try:
                        member = await guild.fetch_member(user_id)
                        await member.add_roles(role, reason="Chosen as captain")
                    except discord.NotFound:
                        self._not_members.add(user_id)
                        continue
                    except discord.HTTPException as exc:
                        log.warning("Can't give the Captain role: %s", exc)
                        problems.append("I couldn't give someone the Captain role.")
                        continue
                    session.add(
                        GivenCaptainRole(
                            guild_id=guild.id, discord_user_id=user_id, role_id=role.id
                        )
                    )
                    await session.commit()
        return " ".join(dict.fromkeys(problems)) or None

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
        await defer_reply(interaction)  # Giving roles can take longer than 3 s.
        if (state := await self._state(interaction)) is None:
            await reply(interaction, _NO_COMPETITION)
            return
        try:
            if state.started:
                raise InvalidInputError("The draft has started, so captains can't be changed.")
            signup_id = decode(player, _captain_candidates(state))
            async with self.bot.session() as session:
                await draft_svc.set_captain(
                    session,
                    state.competition.id,
                    signup_id,
                    captain=signup_id not in _captain_ids(state),
                    now=datetime.now(UTC),
                )
                await session.commit()
                state = await draft_svc.load_draft(session, state.competition.id)
        except InvalidInputError as exc:
            await reply(interaction, f"⚠️ {exc}")
            return
        group = next((g for g in state.captains if signup_id in {s.id for s in g}), [])
        role_line = await self._role_line(interaction, group)
        count = len(state.captains)
        total = f"{count} captain{'s' if count != 1 else ''} so far, partners not counted."
        if group:
            names = " + ".join(escape_markdown(s.osrs_username) for s in group)
            text = f"👑 Captain: **{names}**. {total}"
        else:
            text = f"Not captain anymore. {total}"
        await reply(interaction, text + role_line)

    async def _role_line(self, interaction: discord.Interaction, group: list[Signup]) -> str:
        """Update the roles; what the Host should know about it, if anything."""
        config = await self.bot.guild_config(interaction.guild_id)  # type: ignore[arg-type]
        if config is None or config.captain_role_id is None:
            return "\n-# There's no Captain role yet. Set one with `/init captain_role`."
        try:
            problem = await self.sync_roles(retry=True)
        except Exception:
            log.exception("Couldn't update the Captain role")
            problem = "I couldn't update the Captain role."
        missing = [s for s in group if s.discord_user_id in self._not_members]
        lines = [f"⚠️ {problem}"] if problem else []
        if missing:
            names = ", ".join(escape_markdown(s.osrs_username) for s in missing)
            lines.append(f"⚠️ No Captain role for {names}: not in this server.")
        return "".join(f"\n{line}" for line in lines)

    @captain.autocomplete("player")
    async def _captain_autocomplete(self, interaction: discord.Interaction, typed: str) -> Choices:
        if await host_denial(interaction) or (state := await self._state(interaction)) is None:
            return []
        return captain_choices(state, typed)
