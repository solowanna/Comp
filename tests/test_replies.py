import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from bot.replies import defer_reply, reply


def _interaction(*, ephemeral: bool | None):
    """A fake interaction that records calls in order. ephemeral None: a slash command."""
    calls: list[str] = []
    done = False

    def record(name, result=None, *, responds=False):
        async def call(*args, **kwargs):
            nonlocal done
            done = done or responds
            calls.append(name)
            return result

        return call

    message = None
    if ephemeral is not None:
        message = SimpleNamespace(flags=SimpleNamespace(ephemeral=ephemeral))
    interaction = SimpleNamespace(
        message=message,
        extras={},
        response=SimpleNamespace(
            is_done=lambda: done,
            defer=record("defer", responds=True),
            send_message=record("send_message", responds=True),
        ),
        followup=SimpleNamespace(send=record("followup", Mock(delete=AsyncMock()))),
        delete_original_response=record("delete_old"),
    )
    return interaction, calls


def test_reply_to_private_message_replaces_it_after_sending():
    interaction, calls = _interaction(ephemeral=True)
    asyncio.run(reply(interaction, "next"))
    assert calls == ["defer", "followup", "delete_old"]


def test_reply_never_deletes_public_messages():
    for ephemeral in (False, None):  # A public button (host panel), a slash command.
        interaction, calls = _interaction(ephemeral=ephemeral)
        asyncio.run(reply(interaction, "hi"))
        assert calls == ["send_message"]

        interaction, calls = _interaction(ephemeral=ephemeral)
        asyncio.run(defer_reply(interaction))
        asyncio.run(reply(interaction, "hi"))
        assert calls == ["defer", "followup"]


def test_defer_reply_then_reply_replaces_private_message():
    interaction, calls = _interaction(ephemeral=True)
    asyncio.run(defer_reply(interaction))
    asyncio.run(reply(interaction, "done"))
    assert calls == ["defer", "followup", "delete_old"]


def test_old_message_is_kept_when_asked_or_after_a_plain_defer():
    interaction, calls = _interaction(ephemeral=True)
    asyncio.run(reply(interaction, "error", replace=False))
    assert calls == ["send_message"]

    interaction, calls = _interaction(ephemeral=True)
    asyncio.run(interaction.response.defer())
    asyncio.run(reply(interaction, "error"))
    assert calls == ["defer", "followup"]
