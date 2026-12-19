from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from bot.replies import reply
from bot.services.guild_config import save_guild_config

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)

_NEEDED_PERMS = {"view_channel": "View Channel", "send_messages": "Send Messages"}
_NEEDED_PERMS_EMBED = {**_NEEDED_PERMS, "embed_links": "Embed Links"}


def _missing_bot_perms(channel: discord.TextChannel, needed: dict[str, str]) -> list[str]:
    perms = channel.permissions_for(channel.guild.me)
    return [label for attr, label in needed.items() if not getattr(perms, attr)]


class SetupCog(commands.Cog):
    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="init", description="Set the Host role and the bot's channels for this server."
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        host_role="The Host role: can do everything with competitions",
        announcement_channel="Public channel where players see competition news",
        admin_channel="Hosts-only competition admin channel for the host panels",
        signup_channel="Public channel that lists who signed up (one message per player)",
        draft_channel="Private channel for the draft (Hosts, captains). Leave out to keep it",
    )
    async def init(
        self,
        interaction: discord.Interaction,
        host_role: discord.Role,
        announcement_channel: discord.TextChannel,
        admin_channel: discord.TextChannel,
        signup_channel: discord.TextChannel,
        draft_channel: discord.TextChannel | None = None,
    ) -> None:
        # default_permissions only hides the command in the UI; enforce it here too.
        if not interaction.permissions.manage_guild:
            await reply(interaction, "You need the **Manage Server** permission to run `/init`.")
            return
        if host_role.is_default() or host_role.managed:
            await reply(
                interaction,
                "Pick a normal role for Hosts (not @everyone or a bot/integration role).",
            )
            return
        if admin_channel.id in (announcement_channel.id, signup_channel.id):
            await reply(
                interaction,
                "The competition admin channel (Hosts only) must be different from the public "
                "announcement and signup channels. Nothing was saved.",
            )
            return

        if draft_channel and draft_channel.id in (announcement_channel.id, signup_channel.id):
            await reply(
                interaction,
                "The draft channel must be different from the public announcement and signup "
                "channels. Nothing was saved.",
            )
            return

        async with self.bot.session() as session:
            config = await save_guild_config(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                host_role_id=host_role.id,
                announcement_channel_id=announcement_channel.id,
                admin_channel_id=admin_channel.id,
                signup_channel_id=signup_channel.id,
                draft_channel_id=draft_channel.id if draft_channel else None,
                updated_by_id=interaction.user.id,
            )
            await session.commit()
        log.info("Guild %s configured by %s", interaction.guild_id, interaction.user)

        lines = [
            "**Bot set up for this server:**",
            f"Host role: {host_role.mention}",
            f"Announcement channel: {announcement_channel.mention}",
            f"Competition admin channel: {admin_channel.mention}",
            f"Signup channel: {signup_channel.mention}",
            "Draft channel: "
            + (f"<#{config.draft_channel_id}>" if config.draft_channel_id else "not set"),
        ]

        warnings = []
        channels = [
            ("announcement channel", announcement_channel, _NEEDED_PERMS_EMBED),
            ("competition admin channel", admin_channel, _NEEDED_PERMS_EMBED),
            ("signup channel", signup_channel, _NEEDED_PERMS),
        ]
        if draft_channel:
            channels.append(("draft channel", draft_channel, _NEEDED_PERMS_EMBED))
        for label, channel, needed in channels:
            if missing := _missing_bot_perms(channel, needed):
                warnings.append(f"I'm missing {', '.join(missing)} in the {label}.")
        everyone = admin_channel.guild.default_role
        if admin_channel.permissions_for(everyone).view_channel:
            warnings.append(
                "The competition admin channel is visible to everyone. Players can't use the "
                "panel buttons, but they can see them. Consider making it Hosts-only."
            )
        if draft_channel and draft_channel.permissions_for(everyone).view_channel:
            warnings.append(
                "The draft channel is visible to everyone, so they can follow the draft there."
            )
        if not signup_channel.permissions_for(everyone).view_channel:
            warnings.append(
                "The signup channel isn't visible to everyone, but it's meant to be public."
            )
        if warnings:
            lines += ["", "**Warnings:**", *(f"⚠️ {w}" for w in warnings)]
        lines += ["", "Run `/init` again any time to change these."]
        await reply(interaction, "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
