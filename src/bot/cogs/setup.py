from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from bot.cogs.captains import role_problem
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


def _captain_role_refusal(role: discord.Role, host_role: discord.Role) -> str | None:
    """Hosts hand this role out with /captain, so it must not give any power over the server."""
    if role.is_default() or role.managed:
        return "Pick a normal role for captains (not @everyone or a bot/integration role)."
    if role == host_role:
        return "The Captain role must be different from the Host role: Hosts can do everything."
    perms = role.permissions
    if perms.administrator or perms.manage_guild or perms.manage_roles:
        return "The Captain role can't have permission to manage the server or its roles."
    return None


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
        captain_role="Optional: I give this role to the captains. Left out: stays as it is",
    )
    async def init(
        self,
        interaction: discord.Interaction,
        host_role: discord.Role,
        announcement_channel: discord.TextChannel,
        admin_channel: discord.TextChannel,
        signup_channel: discord.TextChannel,
        captain_role: discord.Role | None = None,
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
        if captain_role is not None and (problem := _captain_role_refusal(captain_role, host_role)):
            await reply(interaction, f"{problem} Nothing was saved.")
            return
        if admin_channel.id in (announcement_channel.id, signup_channel.id):
            await reply(
                interaction,
                "The competition admin channel (Hosts only) must be different from the public "
                "announcement and signup channels. Nothing was saved.",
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
                captain_role_id=captain_role.id if captain_role else None,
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
            f"Captain role: <@&{config.captain_role_id}>"
            if config.captain_role_id
            else "Captain role: not set",
        ]

        warnings = []
        channels = [
            ("announcement channel", announcement_channel, _NEEDED_PERMS_EMBED),
            ("competition admin channel", admin_channel, _NEEDED_PERMS_EMBED),
            ("signup channel", signup_channel, _NEEDED_PERMS),
        ]
        for label, channel, needed in channels:
            if missing := _missing_bot_perms(channel, needed):
                warnings.append(f"I'm missing {', '.join(missing)} in the {label}.")
        if captain_role is not None and (problem := role_problem(captain_role)):
            warnings.append(problem)
        everyone = admin_channel.guild.default_role
        if admin_channel.permissions_for(everyone).view_channel:
            warnings.append(
                "The competition admin channel is visible to everyone. Players can't use the "
                "panel buttons, but they can see them. Consider making it Hosts-only."
            )
        if not signup_channel.permissions_for(everyone).view_channel:
            warnings.append(
                "The signup channel isn't visible to everyone, but it's meant to be public."
            )
        if warnings:
            lines += ["", "**Warnings:**", *(f"⚠️ {w}" for w in warnings)]
        lines += ["", "Run `/init` again any time to change these."]
        await reply(interaction, "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
