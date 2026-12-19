from __future__ import annotations

import contextlib
import logging
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands
from discord.utils import format_dt

from bot.announcements import delete_messages
from bot.checks import host_denial, is_host
from bot.db.models import Competition, Donation, Signup
from bot.domain import (
    CaptainPreference,
    CombatAchievementTier,
    DonationKind,
    EhbRange,
    InvalidInputError,
    PartnerTakenError,
    format_gp,
    normalize_osrs_username,
)
from bot.donation_text import describe_donation, display_names, donated_lines
from bot.replies import REPLY_TTL, reply
from bot.services import competitions as svc
from bot.services import donations as donations_svc

if TYPE_CHECKING:
    from bot.client import CompBot

log = logging.getLogger(__name__)

CAPTAIN_LABELS = {
    CaptainPreference.YES: "Yes",
    CaptainPreference.NO: "No",
    CaptainPreference.MAYBE: "Maybe",
}

_SPACER = "\u200b"  # Empty inline field: keeps signup details in rows of two.
_BUYIN_TTL = 15  # Seconds before /buyin replies (confirmation and errors) disappear.


# --- Embeds -----------------------------------------------------------------


def _rsn(signup: Signup) -> str:
    return discord.utils.escape_markdown(signup.osrs_username)


def _colour(signup: Signup, default: discord.Colour) -> discord.Colour:
    """Card colour: yellow until the player has bought in (red once dropped out)."""
    if signup.dropped_out_at is not None:
        return discord.Colour.red()
    if signup.bought_in_at is None:
        return discord.Colour.yellow()
    return default


@dataclass(frozen=True)
class SignupExtras:
    """Donation info shown on a signup's cards, loaded by load_extras."""

    donations: tuple[Donation, ...] = ()  # What the player donated to this competition.
    paid_by: int | None = None  # Donor whose buy-in donation paid this player's buy-in.


async def load_extras(bot: CompBot, signup: Signup) -> SignupExtras:
    async with bot.session() as session:
        donations = await donations_svc.donor_donations(
            session,
            competition_id=signup.competition_id,
            donor_discord_user_id=signup.discord_user_id,
        )
        donation = (
            await session.get(Donation, signup.bought_in_donation_id)
            if signup.bought_in_donation_id
            else None
        )
    return SignupExtras(
        donations=tuple(donations),
        paid_by=donation.donor_discord_user_id if donation else None,
    )


def _buy_in_status(signup: Signup, extras: SignupExtras) -> str:
    if signup.bought_in_at is None:
        return "⏳ Not yet"
    by = f" by <@{signup.bought_in_by_id}>" if signup.bought_in_by_id else ""
    paid = f"\n💝 Paid by <@{extras.paid_by}>'s donation" if extras.paid_by else ""
    return f"✅ Bought in {format_dt(signup.bought_in_at, 'f')}{by}{paid}"


def _add_details(
    embed: discord.Embed,
    signup: Signup,
    extras: SignupExtras | None = None,
    *,
    partner_status: str | None = None,
) -> discord.Embed:
    """The signup's answers (two rows of two fields), partner, buy-in status and the
    player's donations."""
    extras = extras or SignupExtras()
    ca = signup.ca_tier.label if signup.ca_tier else "Not given"
    embed.add_field(name="🧑 OSRS username", value=_rsn(signup))
    embed.add_field(name="👑 Captain", value=CAPTAIN_LABELS[signup.captain])
    embed.add_field(name=_SPACER, value=_SPACER)
    embed.add_field(name="📈 Estimated EHB", value=signup.ehb_range.value)
    embed.add_field(name="⚔️ Combat Achievements", value=ca)
    embed.add_field(name=_SPACER, value=_SPACER)
    partner = signup.partner_discord_user_id
    partner_text = f"<@{partner}>" if partner else "None"
    if partner and partner_status:
        partner_text += f"\n{partner_status}"
    embed.add_field(name="🤝 Partner", value=partner_text, inline=False)
    embed.add_field(name="💰 Buy-in", value=_buy_in_status(signup, extras), inline=False)
    if extras.donations:
        embed.add_field(
            name="💝 Donations",
            value="\n".join(describe_donation(d) for d in extras.donations),
            inline=False,
        )
    return embed


def public_signup_embed(signup: Signup, extras: SignupExtras | None = None) -> discord.Embed:
    """Public signup channel: "<user> (<RSN>) has signed up", plus "and bought in" once a
    Host marked the buy-in (removed again if it's undone), and the player's donations."""
    extras = extras or SignupExtras()
    status = "has signed up and bought in 💰" if signup.bought_in_at else "has signed up"
    if signup.bought_in_at and extras.paid_by:
        status += f" (thanks to <@{extras.paid_by}>)"
    lines = [f"✅ <@{signup.discord_user_id}> (**{_rsn(signup)}**) {status}"]
    if extras.donations:
        lines.append(donated_lines(list(extras.donations)))
    return discord.Embed(
        description="\n".join(lines),
        colour=_colour(signup, discord.Colour.green()),
    )


def _dropped_by(signup: Signup) -> str:
    """Who dropped the player out: a Host (mentioned) or the player themselves."""
    by = signup.dropped_out_by_id
    if by and by != signup.discord_user_id:
        return f"<@{by}> (Host)"
    return "the player themselves"


def admin_signup_embed(signup: Signup, extras: SignupExtras | None = None) -> discord.Embed:
    """Competition admin channel: all details for Hosts, marked if they dropped out."""
    if signup.dropped_out_at is not None:
        embed = discord.Embed(
            title=f"🚪 {signup.osrs_username} (dropped out)",
            description=f"Signup by <@{signup.discord_user_id}>\n"
            f"🚪 **Dropped out by** {_dropped_by(signup)}\n"
            f"🕒 {format_dt(signup.dropped_out_at, 'F')}",
            colour=discord.Colour.red(),
        )
    else:
        embed = discord.Embed(
            title=f"📝 {signup.osrs_username}",
            description=f"Signup by <@{signup.discord_user_id}>",
            colour=_colour(signup, discord.Colour.blurple()),
        )
    _add_details(embed, signup, extras)
    return embed


def partner_status(signup: Signup, partner: Signup | None, *, signups_open: bool) -> str:
    """For the player: whether their partner choice counts. Both have to name each other.
    partner: the chosen partner's own signup, if there is one."""
    if partner is None or partner.dropped_out_at is not None:
        return "⏳ Not signed up (yet). They have to sign up and name you too."
    if partner.partner_discord_user_id == signup.discord_user_id:
        return "✅ You named each other, so you'll be in the same team."
    if svc.has_other_partner(partner, signup.discord_user_id):
        choose = " You can choose someone else with **Edit**." if signups_open else ""
        return f"⚠️ They chose someone else, so you're not partners.{choose}"
    return "⏳ They haven't named you yet. You're only partners if they do."


async def load_overview(
    bot: CompBot, competition: Competition, signup: Signup, *, title: str
) -> discord.Embed:
    """The player's own view of their signup (ephemeral)."""
    partner = None
    if signup.partner_discord_user_id is not None:
        async with bot.session() as session:
            partner = await svc.get_signup(
                session,
                competition_id=competition.id,
                discord_user_id=signup.partner_discord_user_id,
            )
    signups_open = datetime.now(UTC) < competition.signup_deadline
    status = partner_status(signup, partner, signups_open=signups_open)
    return overview_embed(competition, signup, title=title, partner_status=status)


def overview_embed(
    competition: Competition, signup: Signup, *, title: str, partner_status: str
) -> discord.Embed:
    embed = discord.Embed(title=title, colour=_colour(signup, discord.Colour.green()))
    _add_details(embed, signup, partner_status=partner_status)
    embed.add_field(
        name="⏰ Signups close",
        value=f"{format_dt(competition.signup_deadline, 'F')} "
        f"({format_dt(competition.signup_deadline, 'R')})",
        inline=False,
    )
    return embed


# --- Signup messages (public signup channel + competition admin channel) ------


async def _post_or_edit(
    bot: CompBot,
    *,
    channel_id: int,
    old: tuple[int | None, int | None],
    embed: discord.Embed,
    view: ui.View | None,
) -> int | None:
    """Edit the tracked message `old` (channel_id, message_id) if it's still in `channel_id`,
    otherwise post a new one there. Returns the new message's id, or None if nothing new.

    view=None removes any buttons from an edited message.
    """
    channel = bot.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel | discord.Thread):
        log.warning("Channel %s not found", channel_id)
        return None
    kwargs: dict = {
        "embed": embed,
        "view": view,
        "allowed_mentions": discord.AllowedMentions.none(),
    }

    old_channel_id, old_message_id = old
    if old_message_id is not None and old_channel_id == channel.id:
        try:
            # content=None clears the text of messages from before signups were embeds.
            await channel.get_partial_message(old_message_id).edit(content=None, **kwargs)
            return None
        except discord.NotFound:
            pass  # Message was deleted: post a new one below.
        except discord.HTTPException:
            log.exception("Failed to edit message %s", old_message_id)
            return None
    try:
        message = await channel.send(**kwargs)
    except discord.HTTPException:
        log.exception("Failed to post signup message in %s", channel)
        return None
    return message.id


async def _remember(
    bot: CompBot, signup: Signup, *, channel_id: int | None, message_id: int | None, admin: bool
) -> None:
    async with bot.session() as session:
        await svc.set_signup_message(
            session, signup.id, channel_id=channel_id, message_id=message_id, admin=admin
        )
        await session.commit()


def admin_card_view(signup: Signup, *, back: bool = False) -> ui.View:
    """The buttons for a signup's admin card (also on a Host's /signup-status card).

    back: add a Back button to the Manage menu's player picker."""
    if signup.dropped_out_at is not None:
        view = admin_dropped_out_view(signup.id)
    else:
        view = admin_signup_view(signup)
    if back:
        from bot.host_panel import PlayerSignupButton, back_button

        view.add_item(back_button(PlayerSignupButton, signup.competition_id))
    return view


def _card_has_back(message: discord.Message | None) -> bool:
    """Whether a signup card was opened from the Manage menu (so it keeps its Back button
    when it's updated)."""
    return message is not None and any(
        re.fullmatch(r"comp:\d+:player", getattr(button, "custom_id", None) or "")
        for row in message.components
        for button in getattr(row, "children", ())
    )


async def _refresh_status_card(interaction: discord.Interaction, signup: Signup) -> None:
    """After a Host acted from their private signup card, update that card too.

    (An old admin-channel card is deleted by publish_signup instead.)
    """
    message = interaction.message
    if message is None or message.id == signup.admin_message_id:
        return
    extras = await load_extras(interaction.client, signup)  # type: ignore[arg-type]
    with contextlib.suppress(discord.HTTPException):  # Dismissed or expired: skip.
        await interaction.followup.edit_message(
            message.id,
            embed=admin_signup_embed(signup, extras),
            view=admin_card_view(signup, back=_card_has_back(message)),
        )


async def reply_signup_card(
    interaction: discord.Interaction,
    competition_id: int,
    player: discord.abc.User,
    *,
    back: bool = False,
) -> None:
    """Privately show a Host a player's signup card with the Host buttons (buy-in, edit,
    drop out). Caller checks the Host role.

    back: opened from the Manage menu's player picker, so add a Back button to it."""
    from bot.host_panel import PlayerSignupButton, back_view  # host_panel imports this module.

    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        signup = await svc.get_signup(
            session, competition_id=competition_id, discord_user_id=player.id
        )
    if signup is None:
        await reply(
            interaction,
            f"{player.mention} hasn't signed up for this competition.",
            view=back_view(PlayerSignupButton, competition_id) if back else discord.utils.MISSING,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return
    await reply(
        interaction,
        embed=admin_signup_embed(signup, await load_extras(bot, signup)),
        view=admin_card_view(signup, back=back),
        allowed_mentions=discord.AllowedMentions.none(),
    )


async def publish_signup(bot: CompBot, competition: Competition, signup: Signup) -> None:
    """Bring the signup's messages (and the host panel's signup count) up to date.

    - Public signup channel: one message while they're signed up; deleted when they drop
      out (and posted again if they sign up again).
    - No message in the competition admin channel: Hosts see the card privately
      (/signup-status or the host panel's Manage → Player signups); an old one is deleted.

    The message id is stored on the signup, so the message is edited in place.
    """
    config = await bot.guild_config(competition.guild_id)
    if config is None:
        return
    dropped = signup.dropped_out_at is not None
    extras = await load_extras(bot, signup)

    if dropped:
        if signup.message_channel_id is not None and signup.message_id is not None:
            await delete_messages(bot, [(signup.message_channel_id, signup.message_id)])
            await _remember(bot, signup, channel_id=None, message_id=None, admin=False)
    else:
        message_id = await _post_or_edit(
            bot,
            channel_id=config.signup_channel_id,
            old=(signup.message_channel_id, signup.message_id),
            embed=public_signup_embed(signup, extras),
            view=None,
        )
        if message_id is not None:
            await _remember(
                bot, signup, channel_id=config.signup_channel_id, message_id=message_id, admin=False
            )

    # Signups are no longer posted in the competition admin channel (Hosts look a player
    # up privately instead): remove a card posted there before that change.
    if signup.admin_message_channel_id is not None and signup.admin_message_id is not None:
        await delete_messages(bot, [(signup.admin_message_channel_id, signup.admin_message_id)])
        await _remember(bot, signup, channel_id=None, message_id=None, admin=True)

    # Their donations are on the public signup message; without one (dropped out) they
    # get their own donation message instead.
    await sync_donor_message(
        bot,
        competition.guild_id,
        competition,
        signup.discord_user_id,
        donations=list(extras.donations) if dropped else [],
    )

    # Signup count on the host panel. Imported here: host_panel imports this module.
    from bot.host_panel import refresh_host_panel

    await refresh_host_panel(bot, competition)


def donor_embed(donor_id: int, donations: list[Donation]) -> discord.Embed:
    """Public message for a donor without a public signup message."""
    return discord.Embed(
        description=f"<@{donor_id}>\n{donated_lines(donations)}", colour=discord.Colour.pink()
    )


async def sync_donor_message(
    bot: CompBot,
    guild_id: int,
    competition: Competition | None,
    donor_id: int,
    *,
    donations: list[Donation],
) -> None:
    """The donor's own public donation message in the signup channel: shown (posted or
    edited) when `donations` is non-empty, deleted otherwise.

    competition None: held donations (no competition yet); the message is tracked for the
    guild and handed to the next competition when it's created.
    """
    config = await bot.guild_config(guild_id)
    if config is None:
        return
    competition_id = competition.id if competition else None
    async with bot.session() as session:
        old = await donations_svc.get_donor_message(
            session,
            guild_id=guild_id,
            competition_id=competition_id,
            donor_discord_user_id=donor_id,
        )
    old_ref = (old.channel_id, old.message_id) if old else (None, None)
    if not donations:
        if old is not None:
            await delete_messages(bot, [old_ref])
            await _set_donor_message(bot, guild_id, competition_id, donor_id, None, None)
        return
    message_id = await _post_or_edit(
        bot,
        channel_id=config.signup_channel_id,
        old=old_ref,
        embed=donor_embed(donor_id, donations),
        view=None,
    )
    if message_id is not None:
        await _set_donor_message(
            bot, guild_id, competition_id, donor_id, config.signup_channel_id, message_id
        )


async def _set_donor_message(
    bot: CompBot,
    guild_id: int,
    competition_id: int | None,
    donor_id: int,
    channel_id: int | None,
    message_id: int | None,
) -> None:
    async with bot.session() as session:
        await donations_svc.set_donor_message(
            session,
            guild_id=guild_id,
            competition_id=competition_id,
            donor_discord_user_id=donor_id,
            channel_id=channel_id,
            message_id=message_id,
        )
        await session.commit()


async def publish_donor(
    bot: CompBot, guild_id: int, competition: Competition | None, donor_id: int
) -> None:
    """After a donation was added or removed: update wherever the donor's donations show
    (their public signup message and admin card, or their own donation message).

    competition None: the donor's held donations (no competition yet) get their own message.
    """
    if competition is None:
        async with bot.session() as session:
            held = await donations_svc.list_donations(
                session, guild_id=guild_id, competition_id=None
            )
        mine = [d for d in held if d.donor_discord_user_id == donor_id]
        await sync_donor_message(bot, guild_id, None, donor_id, donations=mine)
        return
    async with bot.session() as session:
        signup = await svc.get_signup(
            session, competition_id=competition.id, discord_user_id=donor_id
        )
        donations = await donations_svc.donor_donations(
            session, competition_id=competition.id, donor_discord_user_id=donor_id
        )
    if signup is not None:
        await publish_signup(bot, competition, signup)
    else:
        await sync_donor_message(bot, guild_id, competition, donor_id, donations=donations)


# --- Signup form ----------------------------------------------------------------


@dataclass(frozen=True)
class SignupDraft:
    """What was entered in the signup form, to refill it after an error."""

    username: str = ""
    captain: CaptainPreference | None = None
    ehb: EhbRange | None = None
    ca_tier: CombatAchievementTier | None = None
    partner_id: int | None = None

    @classmethod
    def from_signup(cls, signup: Signup) -> SignupDraft:
        return cls(
            username=signup.osrs_username,
            captain=signup.captain,
            ehb=signup.ehb_range,
            ca_tier=signup.ca_tier,
            partner_id=signup.partner_discord_user_id,
        )


def _hint(errors: dict[str, str], field: str, default: str | None) -> str | None:
    """A field's description: its error (if any) replaces the normal hint."""
    if error := errors.get(field):
        return f"⚠️ {error}"[:100]  # Discord's limit for label descriptions.
    return default


class SignupModal(ui.Modal):
    """Signup form. Players fill in their own; Hosts (as_host) edit someone else's.

    `draft` refills it after an error; `errors` (field name -> message) are shown on the
    fields they belong to ("username", "partner").
    """

    def __init__(
        self,
        bot: CompBot,
        competition: Competition,
        existing: Signup | None,
        *,
        user_id: int,
        as_host: bool = False,
        back: bool = False,
        draft: SignupDraft | None = None,
        errors: dict[str, str] | None = None,
    ) -> None:
        if as_host and existing is not None:
            title = f"Edit signup: {existing.osrs_username}"
        elif existing is not None:
            title = "Edit your signup"
        else:
            title = "Sign up"
        super().__init__(title=title[:45])
        self.bot = bot
        self.competition = competition
        self.existing = existing
        self.user_id = user_id
        self.as_host = as_host
        self.back = back  # The Host's card has a Back button: keep it on the updated card.
        self.draft: SignupDraft | None = None  # Set on submit.

        values = draft or (SignupDraft.from_signup(existing) if existing else SignupDraft())
        errors = errors or {}

        self.username = ui.TextInput(
            placeholder="Your OSRS username",
            min_length=1,
            max_length=12,
            default=values.username or None,
        )
        self.captain = ui.Select(
            placeholder="Choose one",
            options=[
                discord.SelectOption(label=label, value=pref.value, default=values.captain == pref)
                for pref, label in CAPTAIN_LABELS.items()
            ],
        )
        self.ehb = ui.Select(
            placeholder="Your best guess",
            options=[
                discord.SelectOption(label=r.value, value=r.value, default=values.ehb == r)
                for r in EhbRange
            ],
        )
        self.ca_tier = ui.Select(
            placeholder="Choose your tier",
            options=[
                discord.SelectOption(
                    label=tier.label, value=tier.value, default=values.ca_tier == tier
                )
                for tier in CombatAchievementTier
            ],
        )
        self.partner = ui.UserSelect(
            placeholder="Search for a server member",
            min_values=0,
            max_values=1,
            required=False,
            default_values=[discord.Object(id=values.partner_id)] if values.partner_id else [],
        )

        self.add_item(
            ui.Label(
                text="OSRS username",
                description=_hint(errors, "username", None),
                component=self.username,
            )
        )
        self.add_item(ui.Label(text="Do you want to be a captain?", component=self.captain))
        self.add_item(
            ui.Label(text="Estimated EHB", description="Just your own guess", component=self.ehb)
        )
        self.add_item(
            ui.Label(text="Which Combat Achievement tier are you?", component=self.ca_tier)
        )
        self.add_item(
            ui.Label(
                text="Partner (optional)",
                description=_hint(errors, "partner", "Someone you'd like to be in a team with"),
                component=self.partner,
            )
        )

    def _read_draft(self) -> SignupDraft:
        partner = self.partner.values[0] if self.partner.values else None
        return SignupDraft(
            username=self.username.value,
            captain=CaptainPreference(self.captain.values[0]),
            ehb=EhbRange(self.ehb.values[0]),
            ca_tier=CombatAchievementTier(self.ca_tier.values[0]),
            partner_id=partner.id if partner else None,
        )

    def _field_errors(self) -> dict[str, str]:
        """Problems with single fields, checked before saving."""
        errors = {}
        try:
            normalize_osrs_username(self.username.value)
        except InvalidInputError as exc:
            errors["username"] = str(exc)
        partner = self.partner.values[0] if self.partner.values else None
        if partner is not None:
            if partner.id == self.user_id:
                errors["partner"] = "You can't pick yourself as your partner."
            # Discord's member picker can't hide bots, so reject them here (allowed in dev,
            # where bots are handy test partners).
            elif partner.bot and self.bot.settings.app_env != "dev":
                errors["partner"] = "A bot can't be your partner."
        return errors

    async def _offer_retry(
        self, interaction: discord.Interaction, message: str, errors: dict[str, str]
    ) -> None:
        """Reply with the problem and a button that reopens the form, refilled."""
        await reply(
            interaction,
            f"⚠️ {message}\nNothing was saved. Click **Try again** to fix it; "
            "your answers are kept.",
            view=_RetrySignupView(self, errors),
            keep=True,
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.as_host and (denial := await host_denial(interaction)):
            await reply(interaction, denial)
            return
        self.draft = self._read_draft()
        if errors := self._field_errors():
            await self._offer_retry(interaction, "\n⚠️ ".join(errors.values()), errors)
            return

        try:
            async with self.bot.session() as session:
                competition, signup, created = await svc.upsert_signup(
                    session,
                    competition_id=self.competition.id,
                    discord_user_id=self.user_id,
                    osrs_username=normalize_osrs_username(self.draft.username),
                    captain=self.draft.captain,  # type: ignore[arg-type]  # required selects
                    ehb_range=self.draft.ehb,  # type: ignore[arg-type]
                    ca_tier=self.draft.ca_tier,  # type: ignore[arg-type]
                    partner_discord_user_id=self.draft.partner_id,
                    now=datetime.now(UTC),
                    enforce_deadline=not self.as_host,
                )
                await session.commit()
        except PartnerTakenError as exc:
            await self._offer_retry(interaction, str(exc), {"partner": str(exc)})
            return
        except InvalidInputError as exc:
            # Closed signups or a deleted competition: trying again wouldn't help.
            await reply(interaction, str(exc))
            return

        if self.as_host:
            log.info("Signup %s edited by Host %s", signup.id, interaction.user)
            # The updated card takes the place of the one (or the "Try again") they clicked.
            await reply(
                interaction,
                "✅ Signup updated",
                embed=admin_signup_embed(signup, await load_extras(self.bot, signup)),
                view=admin_card_view(signup, back=self.back),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            title = "✅ You're signed up!" if created else "✅ Signup updated"
            embed = await load_overview(self.bot, competition, signup, title=title)
            embed.description = (
                "Use the **Manage signup** button or `/signup` again "
                "to see or change your signup, or to drop out."
            )
            await reply(interaction, embed=embed)
        await publish_signup(self.bot, competition, signup)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Signup modal failed", exc_info=error)
        message = "Something went wrong saving your signup."
        if self.draft is not None and not interaction.response.is_done():
            await self._offer_retry(interaction, message, {})
        else:
            await reply(interaction, f"{message} Please try again.")


class _RetrySignupView(ui.View):
    """ "Try again" after a signup error: reopens the form with the answers and errors."""

    def __init__(self, modal: SignupModal, errors: dict[str, str]) -> None:
        super().__init__(timeout=None)  # Kept until dismissed, so the button keeps working.
        self.modal = modal
        self.errors = errors

    @ui.button(label="Try again", style=discord.ButtonStyle.primary, emoji="✏️")
    async def retry(self, interaction: discord.Interaction, _: ui.Button) -> None:
        old = self.modal
        draft = old.draft
        if draft is not None and "partner" in self.errors:
            # Don't refill a partner that isn't allowed (a bot, themselves, or someone who
            # already has one): go back to the saved one, if any.
            saved = old.existing.partner_discord_user_id if old.existing else None
            draft = replace(draft, partner_id=saved)
        await interaction.response.send_modal(
            SignupModal(
                old.bot,
                old.competition,
                old.existing,
                user_id=old.user_id,
                as_host=old.as_host,
                back=old.back,
                draft=draft,
                errors=self.errors,
            )
        )


# --- Overview for players who already signed up -----------------------------------


class _OverviewView(ui.View):
    """Buttons under a player's signup overview: Edit and Remove partner (while signups
    are open) and Drop out (until the competition ends).

    Remove partner is a button because Discord's member picker in the form has no clear way
    to empty it, and the form has no room for another field."""

    def __init__(self, competition_id: int, *, can_edit: bool, has_partner: bool) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        if not can_edit:
            self.remove_item(self.edit)
        if not (can_edit and has_partner):
            self.remove_item(self.remove_partner)

    async def _load(self, interaction: discord.Interaction):
        """Re-read the competition and the user's active signup; None (after replying) if gone."""
        bot: CompBot = interaction.client  # type: ignore[assignment]
        async with bot.session() as session:
            competition = await svc.get_competition(session, self.competition_id)
            signup = (
                await svc.get_signup(
                    session, competition_id=competition.id, discord_user_id=interaction.user.id
                )
                if competition
                else None
            )
        if competition is None or signup is None or signup.dropped_out_at is not None:
            await reply(interaction, "You're not signed up for this competition anymore.")
            return None
        return competition, signup

    @ui.button(label="Edit", style=discord.ButtonStyle.primary, emoji="✏️")
    async def edit(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if not (loaded := await self._load(interaction)):
            return
        competition, signup = loaded
        if datetime.now(UTC) >= competition.signup_deadline:
            await reply(interaction, "Signups for this competition are closed.")
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        await interaction.response.send_modal(
            SignupModal(bot, competition, signup, user_id=interaction.user.id)
        )

    @ui.button(label="Remove partner", style=discord.ButtonStyle.secondary, emoji="💔")
    async def remove_partner(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if not (loaded := await self._load(interaction)):
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                competition, signup = await svc.remove_partner(
                    session, loaded[1].id, now=datetime.now(UTC)
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        log.info("Partner of signup %s removed by %s", signup.id, interaction.user)
        await reply(
            interaction,
            embed=await load_overview(bot, competition, signup, title="✅ Partner removed"),
            view=_OverviewView(competition.id, can_edit=True, has_partner=False),
        )
        await publish_signup(bot, competition, signup)

    @ui.button(label="Drop out", style=discord.ButtonStyle.danger, emoji="🚪")
    async def drop_out(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if loaded := await self._load(interaction):
            competition, _signup = loaded
            await interaction.response.edit_message(
                content="Are you sure you want to drop out of the competition? "
                "The Hosts will see that you dropped out.",
                view=_ConfirmDropOutView(competition.id),
            )


class _ConfirmDropOutView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id

    @ui.button(label="Yes, drop out", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        bot: CompBot = interaction.client  # type: ignore[assignment]
        now = datetime.now(UTC)
        try:
            async with bot.session() as session:
                competition, signup = await svc.drop_out(
                    session,
                    competition_id=self.competition_id,
                    discord_user_id=interaction.user.id,
                    now=now,
                    by_id=interaction.user.id,
                )
                await session.commit()
        except InvalidInputError as exc:
            await interaction.response.edit_message(
                content=str(exc), embed=None, view=None, delete_after=REPLY_TTL
            )
            return
        log.info("Signup %s dropped out by %s", signup.id, interaction.user)
        content = "You dropped out of the competition."
        if now < competition.signup_deadline:
            content += (
                " Changed your mind? Use **Manage signup** again before signups close "
                f"{format_dt(competition.signup_deadline, 'R')}."
            )
        await interaction.response.edit_message(
            content=content, embed=None, view=None, delete_after=REPLY_TTL
        )
        await publish_signup(bot, competition, signup)

    @ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await interaction.response.edit_message(
            content="You're still signed up.", embed=None, view=None, delete_after=REPLY_TTL
        )


async def open_signup(interaction: discord.Interaction, competition_id: int | None) -> None:
    """Sign up button and /signup: the form if not signed up (or dropped out) and signups
    are open; otherwise an overview of their signup.

    With competition_id=None (the /signup command), targets the competition currently
    open for signups; otherwise (the announcement button) that specific competition.
    """
    bot: CompBot = interaction.client  # type: ignore[assignment]
    now = datetime.now(UTC)
    async with bot.session() as session:
        if competition_id is None:
            competition = await svc.get_signup_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=now,
            )
            if competition is None:
                await reply(interaction, "There's no competition open for signups right now.")
                return
        else:
            competition = await svc.get_competition(session, competition_id)
            if competition is None:
                await reply(interaction, "This competition no longer exists.")
                return
        existing = await svc.get_signup(
            session, competition_id=competition.id, discord_user_id=interaction.user.id
        )

    signups_open = now < competition.signup_deadline
    if existing is not None and existing.dropped_out_at is not None:
        if not signups_open:
            await reply(interaction, "You dropped out of this competition.")
            return
        # Dropped out but signups are open: put them straight back in, same answers.
        try:
            async with bot.session() as session:
                competition, existing = await svc.undo_drop_out(session, existing.id)
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        log.info("Signup %s rejoined by %s", existing.id, interaction.user)
        embed = await load_overview(bot, competition, existing, title="✅ You're back in!")
        embed.description = "You're signed up again with your earlier answers."
        has_partner = existing.partner_discord_user_id is not None
        view = _OverviewView(competition.id, can_edit=True, has_partner=has_partner)
        await reply(interaction, embed=embed, view=view)
        await publish_signup(bot, competition, existing)
        return
    if existing is None:
        if signups_open:
            await interaction.response.send_modal(
                SignupModal(bot, competition, None, user_id=interaction.user.id)
            )
        else:
            await reply(interaction, "Signups for this competition are closed.")
        return

    embed = await load_overview(bot, competition, existing, title="Your signup")
    if now >= competition.ends_at:
        embed.description = "This competition has ended."
        await reply(interaction, embed=embed)
        return
    if not signups_open:
        embed.description = "Signups are closed, so your answers can't be changed anymore."
    has_partner = existing.partner_discord_user_id is not None
    view = _OverviewView(competition.id, can_edit=signups_open, has_partner=has_partner)
    await reply(interaction, embed=embed, view=view)


# --- Persistent buttons -------------------------------------------------------------


class SignupButton(ui.DynamicItem[ui.Button], template=r"signup:(?P<id>\d+)"):
    """Public "Manage signup" button on announcements (sign up, or see/change/drop out);
    works for everyone, survives restarts."""

    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Manage signup",
                style=discord.ButtonStyle.success,
                emoji="📝",
                custom_id=f"signup:{competition_id}",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await open_signup(interaction, self.competition_id)


class EditSignupButton(ui.DynamicItem[ui.Button], template=r"signup-edit:(?P<id>\d+)"):
    """Hosts' "Edit signup" button on a signup's message in the competition admin channel."""

    def __init__(self, signup_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Edit signup",
                style=discord.ButtonStyle.secondary,
                emoji="✏️",
                custom_id=f"signup-edit:{signup_id}",
            )
        )
        self.signup_id = signup_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not (loaded := await _load_signup_for_host(interaction, self.signup_id)):
            return
        competition, signup = loaded
        bot: CompBot = interaction.client  # type: ignore[assignment]
        await interaction.response.send_modal(
            SignupModal(
                bot,
                competition,
                signup,
                user_id=signup.discord_user_id,
                as_host=True,
                back=_card_has_back(interaction.message),
            )
        )


async def _load_signup_for_host(interaction: discord.Interaction, signup_id: int):
    """Host check + the signup and its competition; None (after replying) if not possible."""
    if denial := await host_denial(interaction):
        await reply(interaction, denial)
        return None
    bot: CompBot = interaction.client  # type: ignore[assignment]
    async with bot.session() as session:
        signup = await svc.get_signup_by_id(session, signup_id)
        competition = await svc.get_competition(session, signup.competition_id) if signup else None
    if signup is None or competition is None:
        await reply(interaction, "This signup no longer exists.")
        return None
    if signup.dropped_out_at is not None:
        await reply(interaction, "This player dropped out; their signup can't be changed.")
        return None
    return competition, signup


class HostRemovePartnerButton(ui.DynamicItem[ui.Button], template=r"signup-unpartner:(?P<id>\d+)"):
    """Hosts' "Remove partner" button on a signup card, also after signups close."""

    def __init__(self, signup_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Remove partner",
                style=discord.ButtonStyle.secondary,
                emoji="💔",
                custom_id=f"signup-unpartner:{signup_id}",
            )
        )
        self.signup_id = signup_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _load_signup_for_host(interaction, self.signup_id):
            return
        await interaction.response.defer()  # The card itself shows the change.
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                competition, signup = await svc.remove_partner(
                    session, self.signup_id, now=datetime.now(UTC), enforce_deadline=False
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        log.info("Partner of signup %s removed by Host %s", signup.id, interaction.user)
        await _refresh_status_card(interaction, signup)
        await publish_signup(bot, competition, signup)


class HostDropOutButton(ui.DynamicItem[ui.Button], template=r"signup-drop:(?P<id>\d+)"):
    """Hosts' "Drop out" button on a signup's message in the competition admin channel."""

    def __init__(self, signup_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Drop out",
                style=discord.ButtonStyle.danger,
                emoji="🚪",
                custom_id=f"signup-drop:{signup_id}",
            )
        )
        self.signup_id = signup_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        # No confirm step: "Undo drop out" on the card reverses it.
        if not (loaded := await _load_signup_for_host(interaction, self.signup_id)):
            return
        # No reply: the card itself shows the new status. defer() acknowledges silently.
        await interaction.response.defer()
        competition, signup = loaded
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                competition, signup = await svc.drop_out(
                    session,
                    competition_id=competition.id,
                    discord_user_id=signup.discord_user_id,
                    now=datetime.now(UTC),
                    by_id=interaction.user.id,
                    as_host=True,
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        log.info("Signup %s dropped out by Host %s", signup.id, interaction.user)
        await publish_signup(bot, competition, signup)
        await _refresh_status_card(interaction, signup)


class HostUndoDropOutButton(ui.DynamicItem[ui.Button], template=r"signup-undrop:(?P<id>\d+)"):
    """Hosts' "Undo drop out" button on a dropped-out signup's admin-channel card."""

    def __init__(self, signup_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Undo drop out",
                style=discord.ButtonStyle.success,
                emoji="↩️",
                custom_id=f"signup-undrop:{signup_id}",
            )
        )
        self.signup_id = signup_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if denial := await host_denial(interaction):
            await reply(interaction, denial)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        # No reply: the card itself shows the new status. defer() acknowledges silently.
        await interaction.response.defer()
        try:
            async with bot.session() as session:
                competition, signup = await svc.undo_drop_out(session, self.signup_id)
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        log.info("Signup %s drop-out undone by Host %s", signup.id, interaction.user)
        await publish_signup(bot, competition, signup)
        await _refresh_status_card(interaction, signup)


class HostBuyInButton(ui.DynamicItem[ui.Button], template=r"signup-buyin:(?P<id>\d+):(?P<on>[01])"):
    """Hosts' buy-in toggle on a signup's admin-channel card.

    on=1: "Mark bought in"; on=0: "Undo buy-in". Discord has no yellow buttons, so the
    yellow is on the card itself until the player is marked as bought in.
    """

    def __init__(self, signup_id: int, *, mark: bool) -> None:
        super().__init__(
            ui.Button(
                label="Mark bought in" if mark else "Undo buy-in",
                style=discord.ButtonStyle.secondary,
                emoji="💰" if mark else "↩️",
                custom_id=f"signup-buyin:{signup_id}:{int(mark)}",
            )
        )
        self.signup_id = signup_id
        self.mark = mark

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]), mark=match["on"] == "1")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _load_signup_for_host(interaction, self.signup_id):
            return
        # No reply: the card itself shows the new status. defer() acknowledges silently.
        await interaction.response.defer()
        bot: CompBot = interaction.client  # type: ignore[assignment]
        try:
            async with bot.session() as session:
                competition, signup = await svc.set_buy_in(
                    session,
                    self.signup_id,
                    bought_in=self.mark,
                    by_id=interaction.user.id,
                    now=datetime.now(UTC),
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc))
            return
        action = "marked bought in" if self.mark else "buy-in undone"
        log.info("Signup %s %s by Host %s", signup.id, action, interaction.user)
        await publish_signup(bot, competition, signup)
        await _refresh_status_card(interaction, signup)


def admin_dropped_out_view(signup_id: int) -> ui.View:
    view = ui.View(timeout=None)
    view.add_item(HostUndoDropOutButton(signup_id))
    return view


def admin_signup_view(signup: Signup) -> ui.View:
    view = ui.View(timeout=None)
    view.add_item(HostBuyInButton(signup.id, mark=signup.bought_in_at is None))
    view.add_item(EditSignupButton(signup.id))
    if signup.partner_discord_user_id is not None:
        view.add_item(HostRemovePartnerButton(signup.id))
    view.add_item(HostDropOutButton(signup.id))
    return view


def signup_view(competition_id: int) -> ui.View:
    view = ui.View(timeout=None)
    view.add_item(SignupButton(competition_id))
    return view


@app_commands.guild_only()
class SignupCog(commands.Cog):
    def __init__(self, bot: CompBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="signup", description="Sign up for the current competition, or see your signup."
    )
    async def signup(self, interaction: discord.Interaction) -> None:
        await open_signup(interaction, None)

    async def _current_signup(
        self, interaction: discord.Interaction, player: discord.User, *, ttl: float = REPLY_TTL
    ):
        """The player's signup in the current competition; None (after replying, the reply
        removed after `ttl` seconds) if none."""
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=datetime.now(UTC),
            )
            signup = (
                await svc.get_signup(
                    session, competition_id=competition.id, discord_user_id=player.id
                )
                if competition
                else None
            )
        if competition is None:
            await reply(interaction, "There's no current or upcoming competition.", ttl=ttl)
            return None
        if signup is None:
            await reply(
                interaction,
                f"{player.mention} hasn't signed up for the current competition.",
                allowed_mentions=discord.AllowedMentions.none(),
                ttl=ttl,
            )
            return None
        return competition, signup

    @app_commands.command(
        name="signup-status",
        description="Hosts: see a player's signup for the current competition (only you see it).",
    )
    @app_commands.describe(player="The player to look up")
    @is_host()
    async def signup_status(self, interaction: discord.Interaction, player: discord.User) -> None:
        if not (found := await self._current_signup(interaction, player)):
            return
        competition, _signup = found
        await reply_signup_card(interaction, competition.id, player)

    @app_commands.command(
        name="buyin",
        description="Hosts: mark a player as bought in "
        "(also before they sign up or a competition exists).",
    )
    @app_commands.describe(
        player="The player who bought in",
        donation="Optional: a buy-in donation that pays for it (uses one of its spots)",
    )
    @is_host()
    async def buyin(
        self,
        interaction: discord.Interaction,
        player: discord.User,
        donation: int | None = None,
    ) -> None:
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=datetime.now(UTC),
            )
            signup = (
                await svc.get_signup(
                    session, competition_id=competition.id, discord_user_id=player.id
                )
                if competition
                else None
            )
        if signup is None:  # Also when there's no competition yet: held for the next one.
            await self._pending_buyin(interaction, competition, player, donation)
            return
        if signup.dropped_out_at is not None:
            await reply(
                interaction,
                f"{player.mention} dropped out. Undo the drop-out first (on their card).",
                allowed_mentions=discord.AllowedMentions.none(),
                ttl=_BUYIN_TTL,
            )
            return
        try:
            async with self.bot.session() as session:
                competition, signup = await svc.set_buy_in(
                    session,
                    signup.id,
                    bought_in=True,
                    by_id=interaction.user.id,
                    now=datetime.now(UTC),
                    donation_id=donation,
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc), ttl=_BUYIN_TTL)
            return
        log.info("Signup %s marked bought in by Host %s (/buyin)", signup.id, interaction.user)
        await reply(
            interaction,
            f"💰 {player.mention} (**{_rsn(signup)}**) is marked as bought in"
            + (" (paid by the donation)." if donation else "."),
            allowed_mentions=discord.AllowedMentions.none(),
            ttl=_BUYIN_TTL,
        )
        await publish_signup(self.bot, competition, signup)

    async def _pending_buyin(
        self,
        interaction: discord.Interaction,
        competition: Competition | None,
        player: discord.User,
        donation_id: int | None,
    ) -> None:
        """/buyin for a player who hasn't signed up: applied when they sign up.

        Without a competition, it's held for the next one (assigned when it's created).
        """
        try:
            async with self.bot.session() as session:
                await svc.add_pending_buy_in(
                    session,
                    guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                    competition_id=competition.id if competition else None,
                    discord_user_id=player.id,
                    by_id=interaction.user.id,
                    now=datetime.now(UTC),
                    donation_id=donation_id,
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, str(exc), ttl=_BUYIN_TTL)
            return
        log.info("Pending buy-in for %s recorded by Host %s", player, interaction.user)
        if competition is None:
            message = (
                f"💰 There's no competition yet, so {player.mention} is marked as bought in "
                "for the next one. It's applied as soon as they sign up for it."
            )
        else:
            message = (
                f"💰 {player.mention} hasn't signed up yet, but is marked as bought in. "
                "It's applied as soon as they sign up."
            )
        await reply(
            interaction,
            message,
            allowed_mentions=discord.AllowedMentions.none(),
            ttl=_BUYIN_TTL,
        )
        if competition is None:
            return  # No host panel yet.
        from bot.host_panel import refresh_host_panel  # host_panel imports this module.

        await refresh_host_panel(self.bot, competition)

    @app_commands.command(
        name="pending-buyins",
        description="Hosts: list (and remove) buy-ins of players who haven't signed up yet.",
    )
    @is_host()
    async def pending_buyins(self, interaction: discord.Interaction) -> None:
        from bot.host_panel import show_pending_buy_ins  # host_panel imports this module.

        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=datetime.now(UTC),
            )
        await show_pending_buy_ins(interaction, competition)

    @buyin.autocomplete("donation")
    async def _buyin_donation_choices(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        """Buy-in donations with free spots (this competition's, or held ones if none)."""
        async with self.bot.session() as session:
            competition = await svc.get_current_competition(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]  # guild_only
                now=datetime.now(UTC),
            )
            options = await donations_svc.buy_in_donations_with_spots(
                session,
                guild_id=interaction.guild_id,  # type: ignore[arg-type]
                competition_id=competition.id if competition else None,
            )
        names = await display_names(
            interaction.client, interaction.guild, {d.donor_discord_user_id for d, _ in options}
        )
        choices = []
        for donation, free in options:
            donor = names[donation.donor_discord_user_id]
            who = "captain" if donation.kind is DonationKind.CAPTAINS else "player"
            name = f"{donor}: {format_gp(donation.amount_gp)}, {free} {who} spot(s) left"
            if current.lower() in name.lower():
                choices.append(app_commands.Choice(name=name[:100], value=donation.id))
        return choices[:25]
