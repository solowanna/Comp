import discord
from discord.utils import format_dt

from bot.db.models import Competition


def competition_embed(
    competition: Competition, *, title: str, description: str | None = None
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, colour=discord.Colour.gold())
    embed.add_field(name="Starts", value=format_dt(competition.starts_at, "F"))
    embed.add_field(name="Ends", value=format_dt(competition.ends_at, "F"))
    embed.add_field(name="\u200b", value="\u200b")  # spacer so the draft row starts fresh

    if competition.draft_at is None:
        embed.add_field(name="Draft", value="Not set yet")
        embed.add_field(
            name="Signups close",
            value=f"{format_dt(competition.signup_deadline, 'F')}\n"
            "(at the start, until a draft is set)",
        )
    else:
        embed.add_field(name="Draft", value=format_dt(competition.draft_at, "F"))
        embed.add_field(
            name="Signups close",
            value=f"{format_dt(competition.signup_deadline, 'F')}\n"
            f"({competition.signup_close_hours}h before the draft)",
        )
    return embed
