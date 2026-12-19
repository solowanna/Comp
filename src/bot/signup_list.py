"""Host panel's Manage → Player signups: every signup in one private list, a picker to open a
player's card, and a button to remind the players who haven't bought in yet."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import ui
from discord.utils import escape_markdown, format_dt

from bot.announcements import delete_messages, record_message
from bot.checks import NOT_CONFIGURED_MESSAGE, host_denial
from bot.cogs.signup import reply_signup_card
from bot.db.models import Competition, Signup
from bot.domain import CaptainPreference, format_gp
from bot.host_panel import ManageButton, PlayerSignupButton, back_button, back_view
from bot.replies import REPLY_TTL, defer_reply, reply
from bot.services import competitions as svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)

LIST_TTL = 5 * 60  # Reading the list takes longer than a normal reply.
REMINDER_KIND = "payment_reminder"  # CompetitionMessage.kind
_PER_PAGE = 20
_MAX_PAGE_LENGTH = 3800  # Embed descriptions max 4096.
_MENTIONS_PER_MESSAGE = 70  # A mention is at most 23 characters; messages max 2000.


# --- Text -----------------------------------------------------------------------


def _partner(signup: Signup, active: dict[int, Signup]) -> str:
    """Their partner, and whether that counts: both have to name each other."""
    partner = active.get(signup.partner_discord_user_id or 0)
    if partner is None:
        return f"⚠️ with <@{signup.partner_discord_user_id}> (not signed up)"
    name = escape_markdown(partner.osrs_username)
    if partner.partner_discord_user_id != signup.discord_user_id:
        return f"⚠️ with {name} (didn't name them back)"
    return f"with {name}"


def is_captain(signup: Signup, active: dict[int, Signup]) -> bool:
    """Chosen by a Host, or the partner of someone who is (both named each other)."""
    if signup.dropped_out_at is not None:
        return False
    partner = active.get(signup.partner_discord_user_id or 0)
    return signup.captain_chosen_at is not None or (
        partner is not None
        and partner.partner_discord_user_id == signup.discord_user_id
        and partner.captain_chosen_at is not None
    )


def signup_line(signup: Signup, active: dict[int, Signup]) -> str:
    """One player in the list, with the answers Hosts need for the draft.

    active: everyone who's signed up, by Discord id."""
    parts = [
        f"**{escape_markdown(signup.osrs_username)}** <@{signup.discord_user_id}>",
        f"EHB {signup.ehb_range.value}",
    ]
    if signup.ca_tier is not None:
        parts.append(signup.ca_tier.label)
    if is_captain(signup, active):
        parts.append("👑 **captain**")
    elif signup.captain is CaptainPreference.YES:
        parts.append("wants to be captain")
    elif signup.captain is CaptainPreference.MAYBE:
        parts.append("maybe captain")
    if signup.partner_discord_user_id is not None:
        parts.append(_partner(signup, active))
    return " · ".join(parts)


def list_pages(signups: list[Signup]) -> list[str]:
    """The list as embed-sized pages: not bought in first, then bought in, then dropped out."""
    active = [s for s in signups if s.dropped_out_at is None]
    by_user = {s.discord_user_id: s for s in active}
    sections = (
        ("🟡 Not bought in yet", [s for s in active if s.bought_in_at is None]),
        ("💰 Bought in", [s for s in active if s.bought_in_at is not None]),
        ("🚪 Dropped out", [s for s in signups if s.dropped_out_at is not None]),
    )
    pages: list[str] = []
    page, players = "", 0
    for title, members in sections:
        if not members:
            continue
        heading = f"**{title} ({len(members)})**\n"
        pending_heading = heading  # Written together with its first player.
        for signup in members:
            line = signup_line(signup, by_user) + "\n"
            if players and (
                players >= _PER_PAGE
                or len(page) + len(pending_heading) + len(line) + 1 > _MAX_PAGE_LENGTH
            ):
                pages.append(page)
                page, players = "", 0
                pending_heading = heading  # Repeated on the new page.
            if pending_heading:
                page += ("\n" if page else "") + pending_heading
                pending_heading = ""
            page += line
            players += 1
    if page:
        pages.append(page)
    return pages


def _unpaid(signups: Iterable[Signup]) -> list[Signup]:
    return [s for s in signups if s.dropped_out_at is None and s.bought_in_at is None]


def reminder_messages(competition: Competition, unpaid: list[Signup], now: datetime) -> list[str]:
    """The public reminder; more than one message only if the mentions don't fit."""
    when = (
        f"The competition starts {format_dt(competition.starts_at, 'R')}."
        if now < competition.starts_at
        else "The competition has already started."
    )
    text = (
        f"💰 **Buy-in reminder for {escape_markdown(competition.name)}**\n"
        f"You signed up but haven't bought in yet. The buy-in is "
        f"**{format_gp(competition.buy_in_gp)}**: please pay it to a Host. {when}\n"
    )
    mentions = [f"<@{s.discord_user_id}>" for s in unpaid]
    chunks = [
        " ".join(mentions[i : i + _MENTIONS_PER_MESSAGE])
        for i in range(0, len(mentions), _MENTIONS_PER_MESSAGE)
    ]
    return [text + chunks[0], *chunks[1:]] if chunks else []


# --- List -----------------------------------------------------------------------


async def show_signups(interaction: discord.Interaction, competition: Competition) -> None:
    """Private list of all signups. Caller checks the Host role."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        signups = await svc.all_signups(session, competition.id)
    view = SignupListView(competition, signups, now=datetime.now(UTC))
    await reply(
        interaction,
        embed=view.embed(),
        view=view,
        ttl=LIST_TTL,
        allowed_mentions=discord.AllowedMentions.none(),
    )


class SignupListView(ui.View):
    def __init__(self, competition: Competition, signups: list[Signup], *, now: datetime) -> None:
        super().__init__(timeout=LIST_TTL)
        self.competition = competition
        self.signups = signups
        self.pages = list_pages(signups)
        self.page = 0

        self.select = ui.UserSelect(placeholder="Open a player's signup card…", row=0)
        self.select.callback = self._picked
        self.add_item(self.select)
        if len(self.pages) < 2:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        self._update_page_buttons()
        if not _unpaid(signups) or now >= competition.ends_at:
            self.remove_item(self.remind)
        back = back_button(ManageButton, competition.id)
        back.row = 2
        self.add_item(back)

    def embed(self) -> discord.Embed:
        active = [s for s in self.signups if s.dropped_out_at is None]
        by_user = {s.discord_user_id: s for s in active}
        captains = sum(is_captain(s, by_user) for s in active)
        wishes = [s.captain for s in active if not is_captain(s, by_user)]
        description = (
            "-# Everyone who signed up. Open a player's card to mark the buy-in, edit the "
            "signup or drop them out.\n\n"
        )
        if active:
            description += (
                f"{len(active) - len(_unpaid(active))} of {len(active)} bought in · "
                f"{captains} captain{'s' if captains != 1 else ''} chosen, "
                f"{wishes.count(CaptainPreference.YES)} more want to, "
                f"{wishes.count(CaptainPreference.MAYBE)} maybe\n\n"
            )
        description += self.pages[self.page] if self.pages else "Nobody has signed up yet."
        embed = discord.Embed(
            title=f"🔎 Player signups ({len(active)})",
            description=description,
            colour=discord.Colour.blurple(),
        )
        if len(self.pages) > 1:
            embed.set_footer(text=f"Page {self.page + 1} of {len(self.pages)}")
        return embed

    def _update_page_buttons(self) -> None:
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page >= len(self.pages) - 1

    async def _turn(self, interaction: discord.Interaction, step: int) -> None:
        self.page = min(max(self.page + step, 0), len(self.pages) - 1)
        self._update_page_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await self._turn(interaction, -1)

    @ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await self._turn(interaction, 1)

    @ui.button(label="Remind unpaid", style=discord.ButtonStyle.primary, emoji="🔔", row=2)
    async def remind(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await _confirm_reminder(interaction, self.competition.id)

    async def _picked(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await reply_signup_card(interaction, self.competition.id, self.select.values[0], back=True)


# --- Payment reminder -------------------------------------------------------------


async def _load_reminder(
    interaction: discord.Interaction, competition_id: int
) -> tuple[Competition, list[Signup]] | None:
    """Fresh competition and unpaid players; None (after replying) if there's nobody to remind."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        competition = await svc.get_competition(session, competition_id)
        unpaid = _unpaid(await svc.active_signups(session, competition_id))
    if competition is None:
        await reply(interaction, "This competition no longer exists.")
        return None
    back = back_view(PlayerSignupButton, competition_id)
    if datetime.now(UTC) >= competition.ends_at:
        await reply(interaction, "This competition has already ended.", view=back)
        return None
    if not unpaid:
        await reply(interaction, "Everyone who signed up has bought in. 🎉", view=back)
        return None
    return competition, unpaid


async def _confirm_reminder(interaction: discord.Interaction, competition_id: int) -> None:
    if not (loaded := await _load_reminder(interaction, competition_id)):
        return
    competition, unpaid = loaded
    bot: CompBot = interaction.client  # type: ignore[assignment]
    config = await bot.guild_config(competition.guild_id)
    if config is None:
        await reply(interaction, NOT_CONFIGURED_MESSAGE)
        return
    async with bot.session() as session:
        earlier = await svc.tracked_messages(session, competition.id, REMINDER_KIND)
    people = "1 player" if len(unpaid) == 1 else f"{len(unpaid)} players"
    text = (
        f"🔔 **Remind {people} to buy in?**\n"
        f"-# Posts a public message in <#{config.signup_channel_id}> that pings them."
    )
    if earlier:
        text += (
            f"\n-# The last reminder was {format_dt(earlier[-1].created_at, 'R')}; "
            "the new one replaces it."
        )
    await reply(interaction, text, view=_ConfirmReminderView(competition.id))


class _ConfirmReminderView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        self.add_item(back_button(PlayerSignupButton, competition_id))

    @ui.button(label="Send reminder", style=discord.ButtonStyle.primary, emoji="🔔")
    async def send(self, interaction: discord.Interaction, _: ui.Button) -> None:
        self.stop()  # A double click must not ping everyone twice.
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await defer_reply(interaction)
        # Read again: someone may have bought in since the question was shown.
        if not (loaded := await _load_reminder(interaction, self.competition_id)):
            return
        competition, unpaid = loaded
        bot: CompBot = interaction.client  # type: ignore[assignment]
        result = await post_reminder(bot, competition, unpaid)
        log.info("Payment reminder by %s: %s", interaction.user, result)
        await reply(interaction, result, view=back_view(PlayerSignupButton, competition.id))


async def post_reminder(bot: CompBot, competition: Competition, unpaid: list[Signup]) -> str:
    """Ping the unpaid players in the signup channel, replacing an earlier reminder.

    Returns the result for the Host."""
    config = await bot.guild_config(competition.guild_id)
    if config is None:
        return f"⚠️ {NOT_CONFIGURED_MESSAGE}"
    channel = bot.get_channel(config.signup_channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        return "⚠️ The signup channel wasn't found. Run `/init` again to set it."
    async with bot.session() as session:
        earlier = await svc.tracked_messages(session, competition.id, REMINDER_KIND)
    try:
        for content in reminder_messages(competition, unpaid, datetime.now(UTC)):
            message = await channel.send(
                content,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            )
            await record_message(bot, competition, message, REMINDER_KIND)
    except discord.HTTPException:
        log.exception("Failed to post payment reminder")
        return "⚠️ I couldn't post the reminder (check my permissions in the signup channel)."

    _, failed = await delete_messages(bot, [(m.channel_id, m.message_id) for m in earlier])
    if not failed:  # Otherwise keep tracking them, so they're tried again next time.
        async with bot.session() as session:
            await svc.forget_messages(session, [m.id for m in earlier])
            await session.commit()
    people = "1 player" if len(unpaid) == 1 else f"{len(unpaid)} players"
    return f"🔔 Reminded {people} in <#{config.signup_channel_id}>."
