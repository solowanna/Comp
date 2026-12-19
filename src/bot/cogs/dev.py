"""Dev-only commands. Only loaded when APP_ENV=dev (see CompBot.setup_hook)."""

from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands

from bot.announcements import delete_messages
from bot.domain import (
    CaptainPreference,
    CombatAchievementTier,
    EhbRange,
    InvalidInputError,
    normalize_osrs_username,
)
from bot.fake_players import MAX_RANDOM_PLAYERS, fake_user_id, random_players
from bot.replies import REPLY_TTL, defer_reply, reply
from bot.services import competitions as svc

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from bot.client import CompBot
    from bot.db.models import Signup

log = logging.getLogger(__name__)


MAX_TEST_PLAYERS = 25  # Per command: each one posts a signup message.


def parse_test_names(raw: str) -> list[str]:
    """ "Zezima, Woox" -> OSRS usernames, without duplicates."""
    names = {}
    for part in raw.split(","):
        if part.strip():
            name = normalize_osrs_username(part)
            names.setdefault(name.lower(), name)
    if not names:
        raise InvalidInputError("Fill in at least one name, e.g. `Zezima, Woox`.")
    if len(names) > MAX_TEST_PLAYERS:
        raise InvalidInputError(f"At most {MAX_TEST_PLAYERS} names at a time.")
    return list(names.values())


class _ConfirmResetView(ui.View):
    def __init__(self, bot: CompBot, user_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.bot = bot
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @ui.button(label="Delete everything", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        # Deleting messages can take longer than Discord's 3 s reply window.
        await interaction.response.edit_message(content="Resetting…", view=None)
        guild_id: int = interaction.guild_id  # type: ignore[assignment]  # guild_only

        async with self.bot.session() as session:
            refs = await svc.competition_messages(session, guild_id=guild_id)
            competitions, signups = await svc.delete_all_competitions(session, guild_id)
            await session.commit()
        messages, failed = await delete_messages(self.bot, refs)
        log.warning(
            "Dev reset in guild %s by %s: %d competitions, %d signups, %d messages deleted",
            guild_id,
            interaction.user,
            competitions,
            signups,
            messages,
        )

        lines = [
            f"Deleted {competitions} competition(s), {signups} signup(s) and {messages} "
            "competition message(s). Server setup from `/init` was kept."
        ]
        if failed:
            lines.append(f"⚠️ {failed} message(s) couldn't be deleted (check my permissions).")
        result = await interaction.edit_original_response(content="\n".join(lines))
        await result.delete(delay=REPLY_TTL)

    @ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await interaction.response.edit_message(
            content="Nothing was deleted.", view=None, delete_after=REPLY_TTL
        )


@app_commands.guild_only()
class DevCog(commands.Cog):
    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="dev-reset",
        description="[DEV] Delete all competitions, signups and their messages in this server.",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def dev_reset(self, interaction: discord.Interaction) -> None:
        if not interaction.permissions.manage_guild:
            await reply(interaction, "You need the **Manage Server** permission.")
            return
        await reply(
            interaction,
            "⚠️ **Dev reset:** delete **all** competitions and signups in this server, and "
            "all their messages (announcements, host panels, signup messages)? "
            "This can't be undone.",
            view=_ConfirmResetView(self.bot, interaction.user.id),
        )

    @app_commands.command(
        name="dev-test-comp",
        description="[DEV] Create a test competition: starts in 1 day, runs for 1 week.",
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(players="Fill it with this many random made-up players, e.g. 100")
    async def dev_test_comp(
        self,
        interaction: discord.Interaction,
        players: app_commands.Range[int, 1, MAX_RANDOM_PLAYERS] | None = None,
    ) -> None:
        if not interaction.permissions.manage_guild:
            await reply(interaction, "You need the **Manage Server** permission.")
            return
        # Imported here: cogs.competition imports the host panel, which isn't needed otherwise.
        from bot.cogs.competition import launch_competition

        # Posting the announcement and host panel can take longer than 3 s.
        await interaction.response.defer(ephemeral=True, thinking=True)
        starts_at = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(days=1)
        try:
            message = await launch_competition(
                interaction,
                name="Test competition",
                starts_at=starts_at,
                ends_at=starts_at + timedelta(days=7),
            )
        except InvalidInputError as exc:
            await reply(
                interaction, f"{exc}\nNothing was created. Use `/dev-reset` to clear old ones."
            )
            return
        if players:
            message += "\n" + await self._fill(interaction, players)
        await reply(interaction, message)

    @app_commands.command(
        name="dev-add-players",
        description="[DEV] Sign up made-up players (no Discord account) with random answers.",
    )
    @app_commands.describe(
        names="OSRS names separated by commas, e.g. Zezima, Woox",
        count="Or: add this many players with random names, buy-ins, partners and answers",
        bought_in="Mark them as bought in? Use the same names again to change it (default: no)",
        partners="Make them partners two by two, in this order (default: no)",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def dev_add_players(
        self,
        interaction: discord.Interaction,
        names: str | None = None,
        count: app_commands.Range[int, 1, MAX_RANDOM_PLAYERS] | None = None,
        bought_in: bool = False,
        partners: bool = False,
    ) -> None:
        if not interaction.permissions.manage_guild:
            await reply(interaction, "You need the **Manage Server** permission.")
            return
        if (names is None) == (count is None):
            await reply(interaction, "Fill in either `names` or `count`.")
            return
        if count is not None:
            await defer_reply(interaction)
            await reply(interaction, await self._fill(interaction, count))
            return
        from bot.cogs.signup import publish_signup

        try:
            players = parse_test_names(names or "")
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        guild_id: int = interaction.guild_id  # type: ignore[assignment]  # guild_only
        now = datetime.now(UTC)
        await defer_reply(interaction)  # Posts a message per player.
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(session, guild_id=guild_id, now=now)
            if competition is None:
                await reply(interaction, "There's no competition. Use `/dev-test-comp` first.")
                return
            signups = [
                await add_test_player(
                    session,
                    competition.id,
                    name,
                    bought_in=bought_in,
                    by_id=interaction.user.id,
                    now=now,
                )
                for name in players
            ]
            if partners:
                for a, b in zip(signups[::2], signups[1::2], strict=False):
                    a.partner_discord_user_id = b.discord_user_id
                    b.partner_discord_user_id = a.discord_user_id
            await session.commit()
        for signup in signups:
            await publish_signup(self.bot, competition, signup)
        status = "bought in" if bought_in else "not bought in"
        await reply(interaction, f"Test players ({status}): {', '.join(players)}.")

    async def _fill(self, interaction: discord.Interaction, count: int) -> str:
        """Add random players to the current competition. No message per player in the signup
        channel: with this many, Discord's rate limits would take minutes."""
        from bot.draft_panel import refresh_board
        from bot.host_panel import refresh_host_panel

        now = datetime.now(UTC)
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=now,
            )
            if competition is None:
                return "There's no competition. Use `/dev-test-comp` first."
            signups = await add_random_players(
                session, competition.id, count, by_id=interaction.user.id, now=now
            )
            await session.commit()
        await refresh_host_panel(self.bot, competition)
        await refresh_board(self.bot, competition.id)
        paid = sum(s.bought_in_at is not None for s in signups)
        yes = sum(s.captain is CaptainPreference.YES for s in signups)
        maybe = sum(s.captain is CaptainPreference.MAYBE for s in signups)
        return (
            f"Added {count} random players: {paid} bought in, {yes} want to be captain, {maybe} "
            "maybe, some with partners. They have no messages in the signup channel."
        )


async def add_random_players(
    session: AsyncSession, competition_id: int, count: int, *, by_id: int, now: datetime
) -> list[Signup]:
    taken = {s.osrs_username.lower() for s in await svc.all_signups(session, competition_id)}
    signups = []
    for player in random_players(count, taken):
        _, signup, _ = await svc.upsert_signup(
            session,
            competition_id=competition_id,
            discord_user_id=fake_user_id(player.name),
            osrs_username=player.name,
            captain=player.captain,
            ehb_range=player.ehb,
            ca_tier=player.ca_tier,
            partner_discord_user_id=fake_user_id(player.partner) if player.partner else None,
            now=now,
            enforce_deadline=False,
        )
        if player.bought_in:
            await svc.set_buy_in(session, signup.id, bought_in=True, by_id=by_id, now=now)
        signups.append(signup)
    return signups


async def add_test_player(
    session: AsyncSession,
    competition_id: int,
    name: str,
    *,
    bought_in: bool,
    by_id: int,
    now: datetime,
) -> Signup:
    """Sign up a made-up player, or only update the buy-in if they already exist."""
    user_id = fake_user_id(name)
    signup = await svc.get_signup(session, competition_id=competition_id, discord_user_id=user_id)
    if signup is None:
        _, signup, _ = await svc.upsert_signup(
            session,
            competition_id=competition_id,
            discord_user_id=user_id,
            osrs_username=name,
            captain=random.choice(list(CaptainPreference)),
            ehb_range=random.choice(list(EhbRange)),
            ca_tier=random.choice(list(CombatAchievementTier)),
            partner_discord_user_id=None,
            now=now,
            enforce_deadline=False,  # Also handy for testing a running competition.
        )
    if (signup.bought_in_at is not None) != bought_in:
        await svc.set_buy_in(session, signup.id, bought_in=bought_in, by_id=by_id, now=now)
    return signup
