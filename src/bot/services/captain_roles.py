"""Who should have the Captain role in Discord. Takes an AsyncSession; caller commits.

The bot compares this with who it gave the role to (GivenCaptainRole), see cogs/captains.py.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, GivenCaptainRole
from bot.services.draft import load_draft


async def captain_user_ids(session: AsyncSession, guild_id: int) -> set[int]:
    """The captains (and their partners) of the latest competition. They stay captain after it
    ends, until there's a new one."""
    competition_id = await session.scalar(
        select(Competition.id)
        .where(Competition.guild_id == guild_id)
        .order_by(Competition.ends_at.desc())
        .limit(1)
    )
    if competition_id is None:
        return set()
    state = await load_draft(session, competition_id)
    groups = [t.captains for t in state.teams] if state.started else state.captains
    return {signup.discord_user_id for group in groups for signup in group}


async def given_roles(session: AsyncSession, guild_id: int) -> list[GivenCaptainRole]:
    return list(
        await session.scalars(select(GivenCaptainRole).where(GivenCaptainRole.guild_id == guild_id))
    )
