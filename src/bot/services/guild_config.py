from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import GuildConfig


async def get_guild_config(session: AsyncSession, guild_id: int) -> GuildConfig | None:
    return await session.get(GuildConfig, guild_id)


async def save_guild_config(
    session: AsyncSession,
    *,
    guild_id: int,
    host_role_id: int,
    announcement_channel_id: int,
    admin_channel_id: int,
    signup_channel_id: int,
    captain_role_id: int | None,
    updated_by_id: int,
) -> GuildConfig:
    config = await session.get(GuildConfig, guild_id)
    if config is None:
        config = GuildConfig(guild_id=guild_id)
        session.add(config)
    config.host_role_id = host_role_id
    config.announcement_channel_id = announcement_channel_id
    config.admin_channel_id = admin_channel_id
    config.signup_channel_id = signup_channel_id
    if captain_role_id is not None:  # Optional in /init: left out keeps the current one.
        config.captain_role_id = captain_role_id
    config.updated_by_id = updated_by_id
    await session.flush()
    return config
