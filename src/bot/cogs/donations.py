"""Donations: /donation add (form) and /donation list (also the host panel's Donations button).

Only Hosts. Without a current competition, donations are held for the next one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands, tasks
from sqlalchemy import select

from bot.checks import host_denial, is_host
from bot.db.models import Competition, Donation
from bot.domain import (
    DonationKind,
    InvalidInputError,
    format_gp,
    parse_gp,
    parse_spots,
)
from bot.donation_text import describe_donation, display_names
from bot.replies import REPLY_TTL, reply
from bot.services import competitions as svc
from bot.services import donations as donations_svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)


async def _current_competition(bot: CompBot, guild_id: int) -> Competition | None:
    async with bot.session() as session:
        return await svc.get_current_competition(session, guild_id=guild_id, now=datetime.now(UTC))


async def after_donation_change(
    bot: CompBot, guild_id: int, competition: Competition | None, donor_id: int
) -> None:
    """Update the donor's public message/cards and the host panel's donation total.

    Held donations (no competition) still get the donor's public message."""
    # Imported here: these modules import each other's neighbours at load time.
    from bot.cogs.signup import publish_donor
    from bot.host_panel import refresh_host_panel

    await publish_donor(bot, guild_id, competition, donor_id)
    if competition is not None:
        await refresh_host_panel(bot, competition)


# --- Add form -------------------------------------------------------------------


@dataclass(frozen=True)
class DonationDraft:
    """The form's answers, kept to refill it after an error. The donor comes from the
    command (/donation add donor:), not the form."""

    donor_id: int
    donor_name: str
    amount: str = ""
    kind: DonationKind | None = None
    goal: str = ""
    spots: str = ""


def _hint(errors: dict[str, str], field: str, default: str | None) -> str | None:
    if field in errors:
        return f"⚠️ {errors[field]}"[:100]
    return default


class DonationModal(ui.Modal):
    """The donation form. The donor is picked in the command: a member picker inside the
    form kept closing in Discord's client (it scrolled the form)."""

    def __init__(self, values: DonationDraft, *, errors: dict[str, str] | None = None) -> None:
        super().__init__(title=f"Donation from {values.donor_name}"[:45])
        errors = errors or {}
        self.values = values
        self.draft: DonationDraft | None = None  # Set on submit.

        self.amount = ui.TextInput(
            placeholder="e.g. 50m, 500k or 1.5b",
            max_length=20,
            default=values.amount or None,
        )
        self.kind = ui.Select(
            placeholder="What is it for?",
            options=[
                discord.SelectOption(
                    label=k.label,
                    value=k.value,
                    # Prize pool is preselected on a new form.
                    default=values.kind == k
                    or (values.kind is None and k is DonationKind.PRIZE_POOL),
                )
                for k in DonationKind
            ],
        )
        self.goal = ui.TextInput(
            placeholder="e.g. MVP or Most Vorkath KC",
            required=False,
            max_length=donations_svc.MAX_GOAL_LENGTH,
            default=values.goal or None,
        )
        self.spots = ui.TextInput(
            placeholder="e.g. 5",
            required=False,
            max_length=3,
            default=values.spots or None,
        )
        self.add_item(
            ui.Label(
                text="Amount (GP)",
                description=_hint(errors, "amount", None),
                component=self.amount,
            )
        )
        self.add_item(ui.Label(text="Type", component=self.kind))
        self.add_item(
            ui.Label(
                text="Goal",
                description=_hint(errors, "goal", 'Only for "Prize for a goal"'),
                component=self.goal,
            )
        )
        self.add_item(
            ui.Label(
                text="Number of people",
                description=_hint(errors, "spots", "Only for buy-ins (players or captains)"),
                component=self.spots,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        donor_id = self.values.donor_id
        kind = DonationKind(self.kind.values[0])
        self.draft = DonationDraft(
            donor_id=donor_id,
            donor_name=self.values.donor_name,
            amount=self.amount.value,
            kind=kind,
            goal=self.goal.value,
            spots=self.spots.value,
        )

        errors: dict[str, str] = {}
        amount = spots = None
        try:
            amount = parse_gp(self.amount.value)
        except InvalidInputError as exc:
            errors["amount"] = str(exc)
        if kind is DonationKind.GOAL and not self.goal.value.strip():
            errors["goal"] = "Fill in the goal (e.g. MVP or Most Vorkath KC)."
        if kind.buys_in:
            try:
                spots = parse_spots(self.spots.value)
            except InvalidInputError as exc:
                errors["spots"] = str(exc)
        if errors:
            await _offer_retry(interaction, self.draft, errors)
            return

        bot: CompBot = interaction.client  # type: ignore[assignment]
        competition = await _current_competition(bot, interaction.guild_id)  # type: ignore[arg-type]
        try:
            async with bot.session() as session:
                donation = await donations_svc.add_donation(
                    session,
                    guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                    competition_id=competition.id if competition else None,
                    donor_discord_user_id=donor_id,
                    donor_name=self.values.donor_name,
                    amount_gp=amount,  # type: ignore[arg-type]  # set when no errors
                    kind=kind,
                    goal=self.goal.value,
                    spots=spots,
                    by_id=interaction.user.id,
                )
                await session.commit()
        except InvalidInputError as exc:
            await _offer_retry(interaction, self.draft, {"amount": str(exc)})
            return

        log.info("Donation %s added by Host %s", donation.id, interaction.user)
        where = (
            "It's shown in the public signup channel."
            if competition
            else "There's no competition yet, so it's held for the next one; it's already "
            "shown in the public signup channel."
        )
        await reply(
            interaction,
            f"💝 Added: <@{donor_id}> donated {describe_donation(donation)}. {where}",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await after_donation_change(bot, interaction.guild_id, competition, donor_id)  # type: ignore[arg-type]

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Donation form failed", exc_info=error)
        if self.draft is not None:
            await _offer_retry(interaction, self.draft, {})
        else:
            await reply(interaction, "Something went wrong. Please try again.")


async def _offer_retry(
    interaction: discord.Interaction, draft: DonationDraft, errors: dict[str, str]
) -> None:
    text = "\n".join(f"⚠️ {e}" for e in errors.values()) or "⚠️ Something went wrong."
    await reply(
        interaction,
        f"{text}\nClick **Try again** to fix it; your answers are kept.",
        view=_RetryDonationView(draft, errors),
        keep=True,
    )


class _RetryDonationView(ui.View):
    def __init__(self, draft: DonationDraft, errors: dict[str, str]) -> None:
        super().__init__(timeout=None)  # Kept until dismissed, so the button keeps working.
        self.draft = draft
        self.errors = errors

    @ui.button(label="Try again", style=discord.ButtonStyle.primary, emoji="✏️")
    async def retry(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await interaction.response.send_modal(DonationModal(self.draft, errors=self.errors))


# --- List (and removing a donation added by mistake) ------------------------------------


DONATIONS_HELP = (
    "-# Add one with `/donation add`. Donations count towards the prize pool; buy-in "
    "donations pay for players you pick with `/buyin`."
)


async def show_donations(
    interaction: discord.Interaction, competition: Competition | None, *, back: bool = False
) -> None:
    """Private list of a competition's donations (or the held ones), with a remove picker.

    back: opened from the host panel's Manage menu, so add a Back button to it.
    """
    from bot.host_panel import ManageButton, back_view  # Imports this module's neighbours.

    bot: CompBot = interaction.client  # type: ignore[assignment]
    guild_id: int = interaction.guild_id  # type: ignore[assignment]
    competition_id = competition.id if competition else None
    async with bot.session() as session:
        donations = await donations_svc.list_donations(
            session, guild_id=guild_id, competition_id=competition_id
        )
        used = await donations_svc.spots_used(session, [d.id for d in donations if d.kind.buys_in])
    scope = "this competition" if competition else "the next competition (held)"
    if not donations:
        await reply(
            interaction,
            f"💝 **No donations for {scope} yet**\n{DONATIONS_HELP}",
            view=back_view(ManageButton, competition.id)
            if back and competition
            else discord.utils.MISSING,
        )
        return

    total = sum(d.amount_gp for d in donations)
    lines = []
    for d in donations:
        line = f"<@{d.donor_discord_user_id}>: {describe_donation(d)}"
        if d.kind.buys_in:
            line += f" ({used.get(d.id, 0)}/{d.spots} used)"
        lines.append(line)
    description, shown = f"{DONATIONS_HELP}\n\n", 0
    for line in lines:
        if len(description) + len(line) + 1 > 3900:  # Embed descriptions max 4096.
            break
        description += line + "\n"
        shown += 1
    if shown < len(lines):
        description += f"…and {len(lines) - shown} more"
    embed = discord.Embed(
        title=f"💝 Donations for {scope}: {format_gp(total)}",
        description=description,
        colour=discord.Colour.pink(),
    )
    await reply(
        interaction,
        embed=embed,
        view=_RemoveDonationView(
            await display_names(
                interaction.client,
                interaction.guild,
                {d.donor_discord_user_id for d in donations[-25:]},
            ),
            donations[-25:],
            competition,
            back=back,
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )


class _RemoveDonationView(ui.View):
    """Pick a donation added by mistake, then confirm removing it."""

    def __init__(
        self,
        names: dict[int, str],  # Donor display names (select options can't show mentions).
        donations: list[Donation],
        competition: Competition | None,
        *,
        back: bool,
    ) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition = competition
        self.back = back
        self.select = ui.Select(
            placeholder="Remove a donation added by mistake…",
            options=[
                discord.SelectOption(
                    label=f"{names[d.donor_discord_user_id]}: {format_gp(d.amount_gp)}"[:100],
                    description=(d.kind.label + (f": {d.goal}" if d.goal else ""))[:100],
                    value=str(d.id),
                )
                for d in donations
            ],
        )
        self.select.callback = self._picked
        self.add_item(self.select)
        if back and competition is not None:
            from bot.host_panel import ManageButton, back_button

            self.add_item(back_button(ManageButton, competition.id))

    async def _picked(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        donation_id = int(self.select.values[0])
        await reply(
            interaction,
            "Remove this donation? It's also removed from the public messages.",
            view=_ConfirmRemoveView(donation_id, self.competition, back=self.back),
        )


class _ConfirmRemoveView(ui.View):
    def __init__(self, donation_id: int, competition: Competition | None, *, back: bool) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.donation_id = donation_id
        self.competition = competition
        self.back = back  # Whether the list itself has a Back button.

    @ui.button(label="Remove donation", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        self.remove_item(self.confirm)  # Only Back is left, to see the updated list.
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                donation = await donations_svc.delete_donation(
                    session,
                    self.donation_id,
                    guild_id=interaction.guild_id,  # type: ignore[arg-type]
                )
                await session.commit()
        except InvalidInputError as exc:
            await interaction.response.edit_message(content=str(exc), view=self)
            return
        log.info("Donation %s removed by Host %s", donation.id, interaction.user)
        await interaction.response.edit_message(
            content=f"🗑️ Removed <@{donation.donor_discord_user_id}>'s donation of "
            f"{describe_donation(donation)}.",
            view=self,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await after_donation_change(
            bot, donation.guild_id, self.competition, donation.donor_discord_user_id
        )

    @ui.button(label="Back", style=discord.ButtonStyle.secondary, emoji="◀️")
    async def to_list(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await show_donations(interaction, self.competition, back=self.back)


# --- Commands -------------------------------------------------------------------


@app_commands.guild_only()
class DonationCog(commands.GroupCog, group_name="donation"):
    """Hosts: record and list donations."""

    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.fill_names.start()

    async def cog_unload(self) -> None:
        self.fill_names.cancel()

    @tasks.loop(count=1)
    async def fill_names(self) -> None:
        """Once after starting: donor names for donations from before they were saved."""
        guild = self.bot.get_guild(self.bot.settings.guild_id)
        if guild is None:
            return
        async with self.bot.session() as session:
            donations = await session.scalars(
                select(Donation).where(Donation.guild_id == guild.id, Donation.donor_name.is_(None))
            )
            for donation in donations.all():
                try:
                    member = await guild.fetch_member(donation.donor_discord_user_id)
                except discord.HTTPException:
                    continue  # Left the server: the website shows no Discord name.
                donation.donor_name = member.display_name
            await session.commit()

    @fill_names.before_loop
    async def _wait_for_discord(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="add", description="Hosts: record a donation (held for the next competition if none)."
    )
    @app_commands.describe(donor="Who donated")
    @is_host()
    async def add(self, interaction: discord.Interaction, donor: discord.Member) -> None:
        if donor.bot and self.bot.settings.app_env != "dev":
            await reply(interaction, "A bot can't be a donor.")
            return
        await interaction.response.send_modal(
            DonationModal(DonationDraft(donor_id=donor.id, donor_name=donor.display_name))
        )

    @app_commands.command(
        name="list", description="Hosts: list the donations (and remove one added by mistake)."
    )
    @is_host()
    async def list_(self, interaction: discord.Interaction) -> None:
        competition = await _current_competition(self.bot, interaction.guild_id)  # type: ignore[arg-type]
        await show_donations(interaction, competition)


class PrizePoolCog(commands.Cog):
    """/prizepool: anyone can see the current prize pool (privately)."""

    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="prizepool", description="See the prize pool of the current competition."
    )
    @app_commands.guild_only()
    async def prizepool(self, interaction: discord.Interaction) -> None:
        guild_id: int = interaction.guild_id  # type: ignore[assignment]
        competition = await _current_competition(self.bot, guild_id)
        async with self.bot.session() as session:
            if competition is None:
                held = await donations_svc.donation_totals(
                    session, guild_id=guild_id, competition_id=None
                )
            else:
                counts = await svc.signup_counts(session, competition.id)
                self_paid = await svc.self_paid_buy_ins(session, competition.id)
        if competition is None:
            text = "There's no competition yet."
            if held.count:
                text += f" Donations for the next one so far: **{format_gp(held.total_gp)}**."
            await reply(interaction, text)
            return

        buy_ins = self_paid * competition.buy_in_gp
        lines = [
            f"💰 Buy-ins: {self_paid} × {format_gp(competition.buy_in_gp)} = "
            f"**{format_gp(buy_ins)}**",
            f"💝 Donations: **{format_gp(counts.donations.total_gp)}** ({counts.donations.count})",
        ]
        if counts.donations.spots_used:
            lines.append(
                f"-# {counts.donations.spots_used} buy-in(s) paid by donations are counted "
                "in the donations."
            )
        embed = discord.Embed(
            title=f"🏆 Prize pool: {format_gp(counts.prize_pool_gp)}",
            description="\n".join(lines),
            colour=discord.Colour.gold(),
        )
        await reply(interaction, embed=embed)
