"""Private (ephemeral) replies to commands, buttons and forms, which delete themselves.

Use reply() for every response to a user. Public posts (announcements, host panels,
signup-channel messages) are not replies and stay.
"""

import contextlib
from typing import Any

import discord

# Seconds before a reply removes itself.
REPLY_TTL = 60

_REPLACE = "replace_source"  # interaction.extras: set by defer_reply() for reply().


def _from_private_message(interaction: discord.Interaction) -> bool:
    """Whether this came from a button, select or form opened on a private message."""
    return interaction.message is not None and interaction.message.flags.ephemeral


async def defer_reply(interaction: discord.Interaction) -> None:
    """Call before slow work (over 3 s) that ends in a reply()."""
    if _from_private_message(interaction):
        await interaction.response.defer()  # Keeps the old message until reply() replaces it.
        interaction.extras[_REPLACE] = True
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)


async def reply(
    interaction: discord.Interaction,
    content: str | None = None,
    *,
    keep: bool = False,
    replace: bool = True,
    ttl: float = REPLY_TTL,
    **kwargs: Any,
) -> None:
    """Send an ephemeral reply that's deleted after `ttl` seconds.

    ttl: seconds before it's deleted (default REPLY_TTL), e.g. shorter for quick
    confirmations.
    keep=True: don't delete it (the user dismisses it), e.g. "Try again" after a form
    error, so it's still there when they come back to fix it.

    replace: when the user clicked something on a private message, that message is deleted
    once the new one is there, so they don't pile up. False keeps it. After a plain
    interaction.response.defer() it's always kept (signup cards update themselves).

    Uses the interaction response if it's still unused, otherwise a followup
    (e.g. after defer() or after a modal submit already edited a message).
    """
    kwargs.setdefault("ephemeral", True)
    delete_after = None if keep else ttl
    if replace and not interaction.response.is_done() and _from_private_message(interaction):
        await defer_reply(interaction)
    if interaction.response.is_done():
        message = await interaction.followup.send(content, wait=True, **kwargs)
        if delete_after is not None:
            await message.delete(delay=delete_after)  # Scheduled; errors are ignored.
        if replace and interaction.extras.pop(_REPLACE, False):
            # After the deferred update, the "original response" is the message they clicked.
            with contextlib.suppress(discord.HTTPException):  # Already dismissed or expired.
                await interaction.delete_original_response()
    else:
        await interaction.response.send_message(content, delete_after=delete_after, **kwargs)
