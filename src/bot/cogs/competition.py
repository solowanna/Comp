from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands

from bot.announcements import post_announcement
from bot.checks import host_denial, is_host
from bot.cogs.signup import publish_donor, signup_view
from bot.domain import (
    DATETIME_HINT,
    DEFAULT_BUY_IN_GP,
    MAX_COMPETITION_NAME_LENGTH,
    InvalidInputError,
    gp_input,
    parse_gp,
    parse_utc_datetime,
)
from bot.embeds import competition_embed
from bot.host_panel import send_host_panel
from bot.replies import defer_reply, reply
from bot.services import competitions as svc
from bot.services import donations as donations_svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)


async def launch_competition(
    interaction: discord.Interaction,
    *,
    name: str,
    starts_at: datetime,
    ends_at: datetime,
    buy_in_gp: int = DEFAULT_BUY_IN_GP,
) -> str:
    """Create a competition, announce it (with Sign up button) and post its host panel.

    Raises InvalidInputError if the dates are invalid or overlap another competition.
    Returns the confirmation for the Host. Used by the form and by /dev-test-comp.
    """
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        competition = await svc.create_competition(
            session,
            guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
            name=name,
            starts_at=starts_at,
            ends_at=ends_at,
            buy_in_gp=buy_in_gp,
            created_by_id=interaction.user.id,
            now=datetime.now(UTC),
        )
        await session.commit()

    log.info("Competition %s created by %s", competition.id, interaction.user)
    lines = ["Competition created."]

    embed = competition_embed(
        competition,
        title=f"New competition: {discord.utils.escape_markdown(competition.name)}",
        description="Click **Manage signup** below (or use `/signup`) to join!",
    )
    if warning := await post_announcement(bot, competition, embed, signup_view(competition.id)):
        lines.append(warning)

    if await send_host_panel(bot, competition):
        lines.append("The host panel is posted in the competition admin channel.")
    else:
        lines.append("⚠️ I couldn't post the host panel in the competition admin channel.")

    # Donations held while there was no competition now belong to this one (their public
    # messages too): update them, e.g. onto donors' signup messages later.
    async with bot.session() as session:
        donors = await donations_svc.donor_ids(session, competition.id)
    for donor_id in donors:
        await publish_donor(bot, competition.guild_id, competition, donor_id)
    if donors:
        lines.append(f"💝 Donations from {len(donors)} donor(s) were held for this competition.")
    return "\n".join(lines)


class CreateCompetitionModal(ui.Modal, title="New competition"):
    """Form behind /competition start. Defaults refill it after a validation error."""

    def __init__(
        self,
        *,
        name: str | None = None,
        start: str | None = None,
        end: str | None = None,
        buy_in: str | None = None,
    ):
        super().__init__()
        self.name = ui.TextInput(
            placeholder="e.g. Winter Bingo", max_length=MAX_COMPETITION_NAME_LENGTH, default=name
        )
        self.start = ui.TextInput(placeholder=DATETIME_HINT, default=start)
        self.end = ui.TextInput(placeholder=DATETIME_HINT, default=end)
        self.buy_in = ui.TextInput(
            placeholder="e.g. 5m", max_length=20, default=buy_in or gp_input(DEFAULT_BUY_IN_GP)
        )
        self.add_item(ui.Label(text="Name", component=self.name))
        self.add_item(ui.Label(text="Start (UTC)", component=self.start))
        self.add_item(ui.Label(text="End (UTC)", component=self.end))
        self.add_item(
            ui.Label(
                text="Buy-in (GP)",
                description="What one buy-in costs, e.g. 5m",
                component=self.buy_in,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if denial := await host_denial(interaction):
            await reply(interaction, denial)
            return
        # Posting the announcement and host panel can take longer than 3 s.
        await defer_reply(interaction)
        try:
            message = await launch_competition(
                interaction,
                name=self.name.value,
                starts_at=parse_utc_datetime(self.start.value),
                ends_at=parse_utc_datetime(self.end.value),
                buy_in_gp=parse_gp(self.buy_in.value),
            )
        except InvalidInputError as exc:
            retry = _RetryView(
                name=self.name.value,
                start=self.start.value,
                end=self.end.value,
                buy_in=self.buy_in.value,
            )
            await reply(interaction, f"{exc}\nNothing was created.", view=retry, keep=True)
            return
        await reply(interaction, message)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Create competition modal failed", exc_info=error)
        await reply(interaction, "Something went wrong. Please try again.")


class _RetryView(ui.View):
    """ "Try again" after a validation error: reopens the form with what was typed."""

    def __init__(self, *, name: str, start: str, end: str, buy_in: str) -> None:
        super().__init__(timeout=None)  # Kept until dismissed, so the button keeps working.
        self.values = {"name": name, "start": start, "end": end, "buy_in": buy_in}

    @ui.button(label="Try again", style=discord.ButtonStyle.primary, emoji="✏️")
    async def retry(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await interaction.response.send_modal(CreateCompetitionModal(**self.values))


@app_commands.guild_only()
class CompetitionCog(commands.GroupCog, group_name="competition"):
    """Competition management commands."""

    def __init__(self, bot: CompBot) -> None:
        self.bot = bot
        super().__init__()

    @app_commands.command(name="start", description="Schedule a new competition (opens a form).")
    @is_host()
    async def start(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(CreateCompetitionModal())
