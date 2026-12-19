import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from bot import announcements
from bot.config import Settings
from bot.db.models import Competition


@pytest.mark.parametrize(
    ("website_url", "expected"),
    [("https://comp.example.com", "https://comp.example.com/c/dpqsj88g"), ("", None)],
)
def test_announcement_title_links_to_the_website(monkeypatch, website_url, expected):
    monkeypatch.setattr(announcements, "record_message", AsyncMock())
    channel = Mock(spec=discord.TextChannel, send=AsyncMock())
    bot = SimpleNamespace(
        settings=Settings(
            discord_token="x",
            guild_id=1,
            postgres_user="u",
            postgres_password="p",
            postgres_db="d",
            website_url=website_url,
        ),
        guild_config=AsyncMock(return_value=SimpleNamespace(announcement_channel_id=2)),
        get_channel=lambda _: channel,
    )
    competition = Competition(id=7, guild_id=1, public_key="dpqsj88g")
    embed = discord.Embed(title="New competition: Winter Bingo")

    assert asyncio.run(announcements.post_announcement(bot, competition, embed)) is None
    assert channel.send.await_args.kwargs["embed"].url == expected
