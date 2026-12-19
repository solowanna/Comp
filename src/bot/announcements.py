"""Competition messages: posting announcements, and tracking and deleting what the bot posted."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord

from bot.checks import NOT_CONFIGURED_MESSAGE
from bot.services import competitions as svc

if TYPE_CHECKING:
    from bot.client import CompBot
    from bot.db.models import Competition

log = logging.getLogger(__name__)


async def record_message(
    bot: CompBot, competition: Competition, message: discord.Message, kind: str
) -> None:
    """Track a message posted for a competition, so it can be found (and deleted) later."""
    async with bot.session() as session:
        await svc.track_message(
            session,
            competition_id=competition.id,
            channel_id=message.channel.id,
            message_id=message.id,
            kind=kind,
        )
        await session.commit()


async def post_announcement(
    bot: CompBot,
    competition: Competition,
    embed: discord.Embed,
    view: discord.ui.View | None = None,
    *,
    kind: str = "announcement",
) -> str | None:
    """Post an embed (and optional buttons) about a competition to the announcement channel.

    The embed's title links to the competition's page on the website (if WEBSITE_URL is set).
    The message is tracked for the competition. Returns a warning for Hosts on failure.
    """
    config = await bot.guild_config(competition.guild_id)
    if config is None:
        return f"⚠️ {NOT_CONFIGURED_MESSAGE}"
    channel = bot.get_channel(config.announcement_channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        log.warning("Announcement channel %s not found", config.announcement_channel_id)
        return "⚠️ The announcement channel wasn't found. Run `/init` again to set it."
    embed.url = bot.settings.competition_url(competition.public_key)
    try:
        if view is None:
            message = await channel.send(embed=embed)
        else:
            message = await channel.send(embed=embed, view=view)
    except discord.HTTPException:
        log.exception("Failed to post announcement")
        return "⚠️ I couldn't post the announcement (check my channel permissions)."
    await record_message(bot, competition, message, kind)
    return None


async def delete_messages(bot: CompBot, refs: list[tuple[int, int]]) -> tuple[int, int]:
    """Delete tracked messages by (channel_id, message_id).

    Returns (deleted, failed). Messages that are already gone count as deleted.
    """
    deleted = failed = 0
    for channel_id, message_id in refs:
        try:
            await bot.get_partial_messageable(channel_id).get_partial_message(message_id).delete()
            deleted += 1
        except discord.NotFound:
            deleted += 1  # Already gone.
        except discord.HTTPException:
            log.exception("Couldn't delete message %s in channel %s", message_id, channel_id)
            failed += 1
    return deleted, failed
