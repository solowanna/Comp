"""How donations are described in messages (shared by signup cards, panel and lists)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from bot.domain import DonationKind, format_gp

if TYPE_CHECKING:
    from bot.db.models import Donation


def describe_donation(donation: Donation) -> str:
    """E.g. "**50M GP** for **MVP**" or "**20M GP** to buy in 4 players"."""
    gp = f"**{format_gp(donation.amount_gp)}**"
    spots = donation.spots or 0
    match donation.kind:
        case DonationKind.GOAL:
            return f"{gp} for **{discord.utils.escape_markdown(donation.goal or '')}**"
        case DonationKind.PRIZE_POOL:
            return f"{gp} to the prize pool"
        case DonationKind.BUY_INS:
            return f"{gp} to buy in {spots} player{'s' if spots != 1 else ''}"
        case DonationKind.CAPTAINS:
            return f"{gp} to buy in {spots} captain{'s' if spots != 1 else ''}"
    return gp


def donated_lines(donations: list[Donation]) -> str:
    """The "💝 Donated ..." lines for a donor's public message."""
    return "\n".join(f"💝 Donated {describe_donation(d)}" for d in donations)


async def display_names(
    client: discord.Client, guild: discord.Guild | None, user_ids: set[int]
) -> dict[int, str]:
    """Server display names for users, for places that can't show mentions (select options,
    autocomplete). The bot has no member list (no members intent), so members that aren't
    cached are fetched from Discord; users who left the server fall back to their username.
    """
    names: dict[int, str] = {}
    for user_id in user_ids:
        member = guild.get_member(user_id) if guild else None
        if member is None and guild is not None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                member = None
        if member is not None:
            names[user_id] = member.display_name
            continue
        user = client.get_user(user_id)
        if user is None:
            try:
                user = await client.fetch_user(user_id)
            except discord.HTTPException:
                user = None
        names[user_id] = user.display_name if user else f"User {user_id}"
    return names
