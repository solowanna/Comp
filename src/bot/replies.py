"""Private (ephemeral) replies to commands, buttons and forms, which delete themselves.

Use reply() for every response to a user. Public posts (announcements, host panels,
signup-channel messages) are not replies and stay.
"""

from typing import Any

import discord

# Seconds before a reply removes itself.
REPLY_TTL = 60


async def reply(
    interaction: discord.Interaction,
    content: str | None = None,
    *,
    keep: bool = False,
    ttl: float = REPLY_TTL,
    **kwargs: Any,
) -> None:
    """Send an ephemeral reply that's deleted after `ttl` seconds.

    ttl: seconds before it's deleted (default REPLY_TTL), e.g. shorter for quick
    confirmations.
    keep=True: don't delete it (the user dismisses it), e.g. "Try again" after a form
    error, so it's still there when they come back to fix it.

    Uses the interaction response if it's still unused, otherwise a followup
    (e.g. after defer() or after a modal submit already edited a message).
    """
    kwargs.setdefault("ephemeral", True)
    delete_after = None if keep else ttl
    if interaction.response.is_done():
        message = await interaction.followup.send(content, wait=True, **kwargs)
        if delete_after is not None:
            await message.delete(delay=delete_after)  # Scheduled; errors are ignored.
    else:
        await interaction.response.send_message(content, delete_after=delete_after, **kwargs)
