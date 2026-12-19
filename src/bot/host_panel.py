"""Host panel: a competition admin channel message with buttons to manage one competition.

Buttons are DynamicItems (competition id encoded in custom_id), so they keep working
after the bot restarts. They are registered in CompBot.setup_hook.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import ui
from discord.utils import escape_markdown

from bot.announcements import delete_messages, post_announcement, record_message
from bot.checks import host_denial
from bot.cogs.signup import signup_view
from bot.db.models import Competition
from bot.domain import (
    DATETIME_FORMATS,
    DATETIME_HINT,
    DEFAULT_SIGNUP_CLOSE_HOURS,
    MAX_COMPETITION_NAME_LENGTH,
    InvalidInputError,
    format_gp,
    gp_input,
    parse_close_hours,
    parse_gp,
    parse_utc_datetime,
)
from bot.embeds import competition_embed
from bot.replies import REPLY_TTL, defer_reply, reply
from bot.services import competitions as svc
from bot.services import draft as draft_svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)

CAPTAIN_LINKS_TTL = 5 * 60  # Copying a link per captain takes a while.

_INPUT_FORMAT = DATETIME_FORMATS[0]


def _fmt_input(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).strftime(_INPUT_FORMAT) if dt else None


def panel_embed(competition: Competition, counts: svc.SignupCounts) -> discord.Embed:
    embed = competition_embed(
        competition,
        title="Host panel",
        description="Manage this competition with the buttons below.",
    )
    embed.add_field(name="\u200b", value="\u200b")  # Spacer: signup numbers get their own row.
    embed.add_field(name="👥 Signups", value=f"**{counts.active}**")
    embed.add_field(name="💰 Bought in", value=f"**{counts.bought_in}** / {counts.active}")
    embed.add_field(name="🚪 Dropped out", value=str(counts.dropped))
    embed.add_field(name="⏳ Pending buy-ins", value=str(counts.pending_buy_ins))
    d = counts.donations
    donated = f"**{format_gp(d.total_gp)}** ({d.count})" if d.count else "None yet"
    if d.spots:
        donated += f"\n{d.spots - d.spots_used} of {d.spots} donated buy-ins left"
    embed.add_field(name="💝 Donations", value=donated)
    embed.add_field(
        name="🏆 Prize pool",
        value=f"**{format_gp(counts.prize_pool_gp)}**\nBuy-in: {format_gp(competition.buy_in_gp)}",
    )
    embed.set_footer(text=f"Competition key: {competition.public_key}")
    return embed


async def refresh_host_panel(bot: CompBot, competition: Competition) -> None:
    """Re-render the competition's host panel(s), e.g. after a signup change."""
    async with bot.session() as session:
        counts = await svc.signup_counts(session, competition.id)
        refs = await svc.host_panel_messages(session, competition.id)
    embed = panel_embed(competition, counts)
    for channel_id, message_id in refs:
        message = bot.get_partial_messageable(channel_id).get_partial_message(message_id)
        try:
            # The view too: panels posted before the Manage button get it this way.
            await message.edit(embed=embed, view=panel_view(competition.id))
        except discord.HTTPException:
            log.warning("Couldn't refresh host panel %s", message_id)


def panel_view(competition_id: int) -> ui.View:
    """The panel itself has one button; it opens the private Manage menu."""
    view = ui.View(timeout=None)
    view.add_item(ManageButton(competition_id))
    return view


def manage_view(competition_id: int) -> ui.View:
    """The Manage menu (private to the Host who clicked Manage)."""
    view = ui.View(timeout=REPLY_TTL)
    rows = (
        (EditCompetitionButton, SetDraftButton, DeleteCompetitionButton),  # The competition.
        (PlayerSignupButton, PendingBuyInsButton, DonationsButton),  # Players and money.
        (DraftButton,),
    )
    for row, buttons in enumerate(rows):
        for button in buttons:
            item = button(competition_id)
            item.row = row
            view.add_item(item)
    return view


def back_view(button: type[ui.DynamicItem[ui.Button]], competition_id: int) -> ui.View:
    """Only a Back button. `button` is the one that opens the previous screen (e.g.
    ManageButton for the Manage menu): Back is that same button with another label, so it
    works like it, and reply() replaces the current message."""
    view = ui.View(timeout=REPLY_TTL)
    view.add_item(back_button(button, competition_id))
    return view


def back_button(
    button: type[ui.DynamicItem[ui.Button]], competition_id: int
) -> ui.DynamicItem[ui.Button]:
    back = button(competition_id)  # type: ignore[arg-type]
    back.item.label = "Back"
    back.item.emoji = "◀️"
    back.item.style = discord.ButtonStyle.secondary
    return back


async def send_host_panel(bot: CompBot, competition: Competition) -> bool:
    """Post the panel to the competition admin channel (from /init).

    Returns False if it couldn't be posted.
    """
    config = await bot.guild_config(competition.guild_id)
    if config is None:
        log.warning("Guild %s has no config; run /init", competition.guild_id)
        return False
    channel = bot.get_channel(config.admin_channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        log.warning("Competition admin channel %s not found", config.admin_channel_id)
        return False
    # Real counts: a new competition can already have pending buy-ins (held by /buyin).
    async with bot.session() as session:
        counts = await svc.signup_counts(session, competition.id)
    try:
        message = await channel.send(
            embed=panel_embed(competition, counts),
            view=panel_view(competition.id),
        )
    except discord.HTTPException:
        log.exception("Failed to post host panel")
        return False
    await record_message(bot, competition, message, "host_panel")
    return True


async def _load_for_host(interaction: discord.Interaction, competition_id: int):
    """Shared button guard: Host role + competition still exists."""
    if message := await host_denial(interaction):
        await reply(interaction, message)
        return None
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        competition = await svc.get_competition(session, competition_id)
    if competition is None:
        await reply(interaction, "This competition no longer exists.")
    return competition


class _PanelModal(ui.Modal):
    """Base for panel modals: on success, refresh the panel message in place."""

    def __init__(self, *, title: str, competition_id: int) -> None:
        super().__init__(title=title[:45])
        self.competition_id = competition_id

    async def apply(self, session, competition: Competition) -> str:
        """Validate and change the competition; return a confirmation for the Host."""
        raise NotImplementedError

    async def after_commit(self, bot: CompBot, competition: Competition) -> str | None:
        """Side effects after saving (e.g. announcements). May return an extra line for the Host."""
        return None

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                competition = await svc.get_competition(session, self.competition_id)
                if competition is None:
                    raise InvalidInputError("This competition no longer exists.")
                confirmation = await self.apply(session, competition)
                await session.commit()
        except InvalidInputError as exc:
            # Keep the Manage menu, to open the form again from there.
            await reply(interaction, str(exc), replace=False)
            return

        log.info("%s by %s: %s", type(self).__name__, interaction.user, confirmation)
        # Opened from the private Manage menu: update the panel message itself, not the menu.
        # Updating it and posting announcements can take longer than 3 s.
        await defer_reply(interaction)
        await refresh_host_panel(bot, competition)
        if extra := await self.after_commit(bot, competition):
            confirmation = f"{confirmation}\n{extra}"
        await reply(interaction, confirmation, view=back_view(ManageButton, competition.id))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Host panel modal failed", exc_info=error)
        message = "Something went wrong. Please try again."
        await reply(interaction, message)


class EditCompetitionModal(_PanelModal):
    def __init__(self, competition: Competition) -> None:
        super().__init__(title="Edit competition", competition_id=competition.id)
        self.name = ui.TextInput(default=competition.name, max_length=MAX_COMPETITION_NAME_LENGTH)
        self.start = ui.TextInput(
            default=_fmt_input(competition.starts_at), placeholder=DATETIME_HINT
        )
        self.end = ui.TextInput(default=_fmt_input(competition.ends_at), placeholder=DATETIME_HINT)
        self.buy_in = ui.TextInput(
            default=gp_input(competition.buy_in_gp), placeholder="e.g. 5m", max_length=20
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

    async def apply(self, session, competition: Competition) -> str:
        await svc.update_competition(
            session,
            competition,
            name=self.name.value,
            starts_at=parse_utc_datetime(self.start.value),
            ends_at=parse_utc_datetime(self.end.value),
            buy_in_gp=parse_gp(self.buy_in.value),
        )
        return "Competition updated."


class SetDraftModal(_PanelModal):
    def __init__(self, competition: Competition) -> None:
        super().__init__(title="Set draft", competition_id=competition.id)
        hours = competition.signup_close_hours
        self.draft = ui.TextInput(
            default=_fmt_input(competition.draft_at), placeholder=DATETIME_HINT
        )
        self.hours = ui.TextInput(
            default=str(hours if hours is not None else DEFAULT_SIGNUP_CLOSE_HOURS),
            max_length=3,
        )
        self.add_item(ui.Label(text="Draft date/time (UTC)", component=self.draft))
        self.add_item(
            ui.Label(
                text="Close signups how many hours before?",
                description="Whole hours before the draft",
                component=self.hours,
            )
        )

    async def apply(self, session, competition: Competition) -> str:
        self.rescheduled = competition.draft_at is not None
        await svc.set_draft(
            session,
            competition,
            draft_at=parse_utc_datetime(self.draft.value),
            signup_close_hours=parse_close_hours(self.hours.value),
            now=datetime.now(UTC),
        )
        return (
            "Draft set to "
            f"{discord.utils.format_dt(competition.draft_at, 'F')}. Signups close "
            f"{discord.utils.format_dt(competition.signup_deadline, 'F')}."
        )

    async def after_commit(self, bot: CompBot, competition: Competition) -> str | None:
        """Tell players (announcement channel) about the draft and signup deadline."""
        verb = "rescheduled" if self.rescheduled else "scheduled"
        embed = competition_embed(
            competition,
            title=f"{discord.utils.escape_markdown(competition.name)}: draft {verb}",
            description=(
                f"Signups close {discord.utils.format_dt(competition.signup_deadline, 'R')}. "
                "Click **Manage signup** below (or use `/signup`) to join or change your "
                "signup before then!"
            ),
        )
        return (
            await post_announcement(bot, competition, embed, signup_view(competition.id))
            or "Players were notified in the announcement channel."
        )


class EditCompetitionButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):edit"):
    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Edit details",
                style=discord.ButtonStyle.primary,
                emoji="✏️",
                custom_id=f"comp:{competition_id}:edit",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            await interaction.response.send_modal(EditCompetitionModal(competition))


class SetDraftButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):draft"):
    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Set draft",
                style=discord.ButtonStyle.secondary,
                emoji="📅",
                custom_id=f"comp:{competition_id}:draft",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            await interaction.response.send_modal(SetDraftModal(competition))


class _ConfirmDeleteView(ui.View):
    """Ephemeral "are you sure?" for deleting a competition."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        self.add_item(back_button(ManageButton, competition_id))

    @ui.button(label="Delete competition", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        # Deleting messages can take longer than Discord's 3 s reply window.
        await interaction.response.edit_message(content="Deleting…", view=None)
        bot: CompBot = interaction.client  # type: ignore[assignment]
        async with bot.session() as session:
            competition = await svc.get_competition(session, self.competition_id)
            if competition is None:
                result = await interaction.edit_original_response(
                    content="This competition was already deleted."
                )
                await result.delete(delay=REPLY_TTL)
                return
            refs = await svc.competition_messages(
                session, guild_id=competition.guild_id, competition_id=competition.id
            )
            signups = await svc.delete_competition(session, competition)
            await session.commit()
        deleted, failed = await delete_messages(bot, refs)
        log.warning(
            "Competition %s deleted by %s: %d signups, %d messages",
            self.competition_id,
            interaction.user,
            signups,
            deleted,
        )
        content = (
            f"Deleted the competition, its {signups} signup(s) and {deleted} message(s) "
            "(announcements, host panel, signup messages)."
        )
        if failed:
            content += f"\n⚠️ {failed} message(s) couldn't be deleted (check my permissions)."
        result = await interaction.edit_original_response(content=content)
        await result.delete(delay=REPLY_TTL)


class DeleteCompetitionButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):delete"):
    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Delete",
                style=discord.ButtonStyle.danger,
                emoji="🗑️",
                custom_id=f"comp:{competition_id}:delete",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            await reply(
                interaction,
                "⚠️ Delete the competition from "
                f"{discord.utils.format_dt(competition.starts_at, 'f')} to "
                f"{discord.utils.format_dt(competition.ends_at, 'f')}? This removes it, all its "
                "signups and all its messages (announcements, this host panel, signup "
                "messages). This can't be undone.",
                view=_ConfirmDeleteView(competition.id),
            )


class PendingBuyInsButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):pending"):
    """Hosts: privately list players marked bought in (/buyin) who haven't signed up yet."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Pending buy-ins",
                style=discord.ButtonStyle.secondary,
                emoji="⏳",
                custom_id=f"comp:{competition_id}:pending",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is None:
            return
        await show_pending_buy_ins(interaction, competition, back=True)


PENDING_BUY_INS_HELP = (
    "-# Players marked with `/buyin` before they signed up. They're bought in automatically "
    "when they sign up."
)


async def show_pending_buy_ins(
    interaction: discord.Interaction, competition: Competition | None, *, back: bool = False
) -> None:
    """Privately list pending buy-ins, with a picker to remove one added by mistake.

    back: opened from the Manage menu, so add a Back button to it.

    competition None: the buy-ins held for the next competition. Caller checks the Host role.
    """
    from bot.donation_text import display_names

    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        pending = await svc.pending_buy_ins(
            session,
            competition.id if competition else None,
            guild_id=interaction.guild_id,
        )
    if not pending:
        await reply(
            interaction,
            (
                "⏳ **No pending buy-ins**"
                if competition
                else "⏳ **No buy-ins held for the next competition**"
            )
            + f"\n{PENDING_BUY_INS_HELP}",
            view=back_view(ManageButton, competition.id)
            if back and competition
            else discord.utils.MISSING,
        )
        return
    lines = []
    for p in pending:
        line = (
            f"<@{p.discord_user_id}>, marked {discord.utils.format_dt(p.bought_in_at, 'R')} "
            f"by <@{p.bought_in_by_id}>"
        )
        if p.donation_id is not None:
            line += " 💝 paid by a donation"
        lines.append(line)
    # Embed descriptions are capped at 4096 characters.
    description, shown = f"{PENDING_BUY_INS_HELP}\n\n", 0
    for line in lines:
        if len(description) + len(line) + 1 > 3900:
            break
        description += line + "\n"
        shown += 1
    if shown < len(lines):
        description += f"…and {len(lines) - shown} more"
    embed = discord.Embed(
        title=f"⏳ Pending buy-ins ({len(pending)})"
        if competition
        else f"⏳ Buy-ins held for the next competition ({len(pending)})",
        description=description,
        colour=discord.Colour.yellow(),
    )
    removable = pending[-25:]  # Select menus hold at most 25 options.
    names = await display_names(
        interaction.client, interaction.guild, {p.discord_user_id for p in removable}
    )
    await reply(
        interaction,
        embed=embed,
        view=_RemovePendingView(names, removable, competition, back=back),
        allowed_mentions=discord.AllowedMentions.none(),
    )


class _RemovePendingView(ui.View):
    """Pick a pending buy-in added by mistake, then confirm removing it."""

    def __init__(
        self,
        names: dict[int, str],  # Display names (select options can't show mentions).
        pending: list,
        competition: Competition | None,
        *,
        back: bool,
    ) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.names = names
        self.competition = competition
        self.back = back
        self.select = ui.Select(
            placeholder="Remove a pending buy-in added by mistake…",
            options=[
                discord.SelectOption(
                    label=names[p.discord_user_id][:100],
                    description=(
                        f"Marked {p.bought_in_at:%Y-%m-%d %H:%M} UTC"
                        + (", paid by a donation" if p.donation_id is not None else "")
                    ),
                    value=str(p.id),
                )
                for p in pending
            ],
        )
        self.select.callback = self._picked
        self.add_item(self.select)
        if back and competition is not None:
            self.add_item(back_button(ManageButton, competition.id))

    async def _picked(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await reply(
            interaction,
            "Remove this pending buy-in? The player is no longer marked as bought in "
            "when they sign up; a donation spot it used becomes free again.",
            view=_ConfirmRemovePendingView(
                int(self.select.values[0]), self.competition, back=self.back
            ),
        )


class _ConfirmRemovePendingView(ui.View):
    def __init__(self, pending_id: int, competition: Competition | None, *, back: bool) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.pending_id = pending_id
        self.competition = competition
        self.back = back  # Whether the list itself has a Back button.

    @ui.button(label="Remove pending buy-in", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        self.remove_item(self.confirm)  # Only Back is left, to see the updated list.
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                pending = await svc.remove_pending_buy_in(
                    session,
                    self.pending_id,
                    guild_id=interaction.guild_id,  # type: ignore[arg-type]
                )
                await session.commit()
        except InvalidInputError as exc:
            await interaction.response.edit_message(content=str(exc), view=self)
            return
        log.info(
            "Pending buy-in for %s removed by Host %s", pending.discord_user_id, interaction.user
        )
        await interaction.response.edit_message(
            content=f"🗑️ Removed the pending buy-in for <@{pending.discord_user_id}>.",
            view=self,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if self.competition is not None:
            await refresh_host_panel(bot, self.competition)

    @ui.button(label="Back", style=discord.ButtonStyle.secondary, emoji="◀️")
    async def to_list(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await show_pending_buy_ins(interaction, self.competition, back=self.back)


class DonationsButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):donations"):
    """Hosts: privately list the competition's donations (and remove one added by mistake)."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Donations",
                style=discord.ButtonStyle.secondary,
                emoji="💝",
                custom_id=f"comp:{competition_id}:donations",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is None:
            return
        from bot.cogs.donations import show_donations  # Imports host_panel indirectly.

        await show_donations(interaction, competition, back=True)


class PlayerSignupButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):player"):
    """Hosts: privately list all signups, open a player's card, remind unpaid players."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Player signups",
                style=discord.ButtonStyle.secondary,
                emoji="🔎",
                custom_id=f"comp:{competition_id}:player",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            from bot.signup_list import show_signups  # Imports this module.

            await show_signups(interaction, competition)


class DraftButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):teams"):
    """Hosts: the links to the draft, which is on the website (website/draft_page.py)."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Draft page",
                style=discord.ButtonStyle.secondary,
                emoji="🎯",
                custom_id=f"comp:{competition_id}:teams",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            await show_draft_links(interaction, competition)


async def show_draft_links(
    interaction: discord.Interaction, competition: Competition, *, renew: bool = False
) -> None:
    """The secret link that runs the draft, as a button: Discord fetches links in messages
    for a preview, but not those. Caller checks the Host role."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    if bot.settings.website_url is None:
        await reply(
            interaction,
            "⚠️ The draft is on the website, but `WEBSITE_URL` isn't set, so I can't link to it.",
            view=back_view(ManageButton, competition.id),
        )
        return
    async with bot.session() as session:
        key = await draft_svc.get_draft_key(session, competition.id, renew=renew)
        await session.commit()
    text = (
        "🎯 **Draft page**\n"
        "-# Choose the captains with `/captain` first. **Run the draft** opens the secret page. "
        "Anyone with that link can start the draft, pick, undo and reset, so only share it with "
        "people who may do that. On a livestream, show the public page: the secret link is in "
        "the other one's address bar."
    )
    if renew:
        text = f"✅ There's a new secret link. The old one no longer works.\n\n{text}"
    await reply(interaction, text, view=_DraftLinksView(bot, competition, key))


class _DraftLinksView(ui.View):
    def __init__(self, bot: CompBot, competition: Competition, key: str) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition.id
        public = f"{bot.settings.competition_url(competition.public_key)}/draft"
        secret = bot.settings.draft_url(key)
        self.add_item(ui.Button(label="Run the draft", emoji="🔑", url=secret, row=0))
        self.add_item(ui.Button(label="Public page", emoji="👀", url=public, row=0))
        self.add_item(CaptainLinksButton(competition.id))
        back = back_button(ManageButton, competition.id)
        back.row = 1
        self.add_item(back)

    @ui.button(label="New secret link", style=discord.ButtonStyle.secondary, emoji="♻️", row=1)
    async def renew(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if await _load_for_host(interaction, self.competition_id) is None:
            return
        await reply(
            interaction,
            "♻️ **Make a new secret link?**\n-# The old one stops working right away, also for "
            "anyone who has the page open. The draft itself doesn't change.",
            view=_ConfirmNewLinkView(self.competition_id),
        )


class CaptainLinksButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):captain-links"):
    """Hosts: a secret link per captain's team, to send to them if they pick themselves."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Captain links",
                style=discord.ButtonStyle.secondary,
                emoji="👑",
                custom_id=f"comp:{competition_id}:captain-links",
            ),
            row=0,
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            await show_captain_links(interaction, competition)


def captain_links_embed(bot: CompBot, links: list[draft_svc.CaptainLink]) -> discord.Embed:
    """The links as code: easy to copy, and Discord doesn't fetch them for a preview."""
    lines = [
        "-# Send a captain their own link if they should pick themselves. It only works for "
        "their team, on their turn. Partners share one. Nobody has to use it: you can pick for "
        "every team on your own page.",
    ]
    for link in links:
        names = escape_markdown(" & ".join(link.names))
        team = f"{link.team.name}: " if link.team else ""
        lines.append(f"**{team}{names}**\n`{bot.settings.captain_url(link.key)}`")
    if not links:
        lines.append("There are no captains yet. Choose them with `/captain` first.")
    return discord.Embed(
        title="👑 Captain links",
        description="\n".join(lines)[:4096],
        colour=discord.Colour.gold(),
    )


async def show_captain_links(
    interaction: discord.Interaction, competition: Competition, *, renew: bool = False
) -> None:
    """Caller checks the Host role."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        links = await draft_svc.get_captain_links(session, competition.id, renew=renew)
        await session.commit()
    await reply(
        interaction,
        "✅ All captains have a new link. The old ones no longer work." if renew else None,
        embed=captain_links_embed(bot, links),
        view=_CaptainLinksView(competition.id, renewable=bool(links)),
        ttl=CAPTAIN_LINKS_TTL,
    )


class _CaptainLinksView(ui.View):
    def __init__(self, competition_id: int, *, renewable: bool) -> None:
        super().__init__(timeout=CAPTAIN_LINKS_TTL)
        self.competition_id = competition_id
        if not renewable:
            self.remove_item(self.renew)
        self.add_item(back_button(DraftButton, competition_id))

    @ui.button(label="New captain links", style=discord.ButtonStyle.secondary, emoji="♻️")
    async def renew(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if await _load_for_host(interaction, self.competition_id) is None:
            return
        await reply(
            interaction,
            "♻️ **Make new links for all captains?**\n-# The old ones stop working right away, so "
            "you have to send every captain their new one. Your own link doesn't change.",
            view=_ConfirmNewCaptainLinksView(self.competition_id),
        )


class _ConfirmNewCaptainLinksView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        self.add_item(back_button(CaptainLinksButton, competition_id))

    @ui.button(label="Make new links", style=discord.ButtonStyle.danger, emoji="♻️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            log.info("New captain links for %s by %s", competition.id, interaction.user)
            await show_captain_links(interaction, competition, renew=True)


class _ConfirmNewLinkView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        self.add_item(back_button(DraftButton, competition_id))

    @ui.button(label="Make a new link", style=discord.ButtonStyle.danger, emoji="♻️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is not None:
            log.info("New draft link for %s by %s", competition.id, interaction.user)
            await show_draft_links(interaction, competition, renew=True)


class ManageButton(ui.DynamicItem[ui.Button], template=r"comp:(?P<id>\d+):manage"):
    """The host panel's only button: privately shows the Host what they can do."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Manage",
                style=discord.ButtonStyle.primary,
                emoji="⚙️",
                custom_id=f"comp:{competition_id}:manage",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        competition = await _load_for_host(interaction, self.competition_id)
        if competition is None:
            return
        # No explanations: the button labels say what they do.
        await reply(interaction, "**Manage competition**", view=manage_view(competition.id))
