"""Dev-only commands. Only loaded when APP_ENV=dev (see CompBot.setup_hook)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands

from bot.announcements import delete_messages
from bot.domain import InvalidInputError
from bot.replies import REPLY_TTL, reply
from bot.services import competitions as svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)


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
    async def dev_test_comp(self, interaction: discord.Interaction) -> None:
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
        await reply(interaction, message)
