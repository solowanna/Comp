import discord
from discord import app_commands

NOT_CONFIGURED_MESSAGE = (
    "The bot isn't set up for this server yet. A server admin needs to run `/init` first."
)
NOT_HOST_MESSAGE = "Only Hosts can do this."


async def host_denial(interaction: discord.Interaction) -> str | None:
    """None if the user has the Host role (from /init); otherwise why they can't proceed."""
    if interaction.guild_id is None:
        return NOT_HOST_MESSAGE
    config = await interaction.client.guild_config(interaction.guild_id)  # type: ignore[attr-defined]
    if config is None:
        return NOT_CONFIGURED_MESSAGE
    member = interaction.user
    if isinstance(member, discord.Member) and member.get_role(config.host_role_id) is not None:
        return None
    return NOT_HOST_MESSAGE


def is_host():
    """Slash-command check: allow only members with the Host role."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if message := await host_denial(interaction):
            raise app_commands.CheckFailure(message)
        return True

    return app_commands.check(predicate)
