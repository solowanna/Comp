"""Captains and the draft in Discord: Manage → Captains (any time before the draft), Manage →
Teams & draft (start, reset) and the draft board, one message in the private draft
channel that's updated after every pick.

The rules and data are in draft_rules.py and services/draft.py. Players are shown by OSRS
username everywhere. Nothing is public until a Host announces the teams.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord
from discord import ui
from discord.utils import escape_markdown, format_dt

from bot.announcements import delete_messages, post_announcement, record_message
from bot.checks import NOT_CONFIGURED_MESSAGE, host_denial
from bot.domain import CaptainPreference, InvalidInputError
from bot.draft_rules import describe_sizes
from bot.host_panel import CaptainsButton, DraftButton, ManageButton, back_button, back_view
from bot.replies import REPLY_TTL, defer_reply, reply
from bot.services import competitions as svc
from bot.services import draft as draft_svc
from bot.services.draft import DraftState, DraftTeam

if TYPE_CHECKING:
    from bot.client import CompBot
    from bot.db.models import Signup

log = logging.getLogger(__name__)

DRAFT_TTL = 10 * 60  # These screens stay open longer than a normal reply.
BOARD_KIND = "draft_board"  # CompetitionMessage.kind
TEAMS_KIND = "teams"
_PER_PAGE = 25  # Select menus hold at most 25 options.


def _rsn(signup: Signup) -> str:
    return escape_markdown(signup.osrs_username)


def rsn_names(signups: list[Signup]) -> str:
    return " + ".join(_rsn(s) for s in signups)


def _team(team: DraftTeam) -> str:
    return escape_markdown(team.name)


def _picks(count: int) -> str:
    return f"{count} pick{'s' if count != 1 else ''}"


async def _load(bot: CompBot, competition_id: int) -> DraftState:
    async with bot.session() as session:
        return await draft_svc.load_draft(session, competition_id)


# --- Text -----------------------------------------------------------------------


def player_option(
    signup: Signup, partner: Signup | None, extra: str = "", *, stats: bool = True
) -> discord.SelectOption:
    """A player in a menu: RSN, with what a captain wants to know below it."""
    parts = [extra] if extra else []
    if stats:
        parts.append(f"EHB {signup.ehb_range.value}")
        if signup.ca_tier is not None:
            parts.append(signup.ca_tier.label)
    if partner is not None:
        parts.append(f"with {partner.osrs_username}")
    if signup.bought_in_at is None:
        parts.append("not bought in")
    return discord.SelectOption(
        label=signup.osrs_username,
        description=" · ".join(parts)[:100] or None,
        value=str(signup.id),
        emoji="💰" if signup.bought_in_at is not None else "🟡",
    )


def team_lines(state: DraftState) -> str:
    lines = []
    for team in state.teams:
        captains = {c.id for c in team.captains}
        players = ", ".join(f"👑 {_rsn(p)}" if p.id in captains else _rsn(p) for p in team.players)
        lines.append(f"**{_team(team)}** ({len(team.players)}): {players or 'nobody'}")
    return "\n".join(lines)


def board_embed(state: DraftState) -> discord.Embed:
    lines = []
    now = state.turn
    if now is not None:
        title = f"🎯 Draft · Round {now.round}"
        lines.append(f"## {_team(now.team)}: {_picks(now.picks)}")
        if state.next_team is not None:
            lines.append(f"Next: {_team(state.next_team)}")
    else:
        title = "✅ Draft complete"
    if state.last_team is not None:
        lines.append(f"Last pick: **{rsn_names(state.last_pick)}** → {_team(state.last_team)}")
    lines += ["", team_lines(state)]
    embed = discord.Embed(
        title=title, description="\n".join(lines)[:4096], colour=discord.Colour.gold()
    )
    embed.set_footer(text=f"{len(state.available)} of {state.players} players left to pick")
    return embed


def teams_embed(state: DraftState) -> discord.Embed:
    """Public announcement of the finished draft."""
    return discord.Embed(
        title=f"{escape_markdown(state.competition.name)}: the teams",
        description=team_lines(state)[:4096],
        colour=discord.Colour.gold(),
    )


def _captain_lines(state: DraftState) -> list[str]:
    lines = [f"👑 {rsn_names(group)}" for group in state.captains]
    lines += [f"⚠️ {_rsn(s)} was captain, but dropped out" for s in state.dropped_captains]
    return lines


def captains_embed(state: DraftState) -> discord.Embed:
    explanation = (
        "-# The draft has started, so captains can't be changed. Reset the draft to do that."
        if state.started
        else "-# Choose who will be captain. A captain's partner is automatically captain too. "
        "They get their team when the draft starts. The menu shows who said yes or maybe; for "
        "anyone else, type their name with `/captain`."
    )
    active = [*state.available, *(p for t in state.teams for p in t.players)]
    captains = {s.id for group in state.captains for s in group}
    wishes = [s.captain for s in active if s.id not in captains]
    lines = [explanation, "", *(_captain_lines(state) or ["No captains yet."]), ""]
    lines.append(
        f"**Others:** {wishes.count(CaptainPreference.YES)} want to be captain, "
        f"{wishes.count(CaptainPreference.MAYBE)} maybe"
    )
    return discord.Embed(
        title=f"👑 Captains ({len(state.captains)})",
        description="\n".join(lines)[:4096],
        colour=discord.Colour.gold(),
    )


def setup_embed(state: DraftState) -> discord.Embed:
    lines = [
        "-# Starting the draft makes a team for each captain, in random order. Every turn is 2 "
        "picks; a captain without a partner gets 3 in their first turn.",
        "",
        f"**Players:** {state.players}",
    ]
    if len(state.captains) >= 2:
        lines.append(f"**Teams:** {describe_sizes(state.players, len(state.captains))}")
    else:
        lines.append("**Teams:** choose at least 2 captains first")
    captains = ", ".join(rsn_names(group) for group in state.captains)
    lines.append(f"**👑 Captains ({len(state.captains)}):** {captains or 'none yet'}")
    if state.dropped_captains:
        lines.append(f"**⚠️ Captains who dropped out:** {rsn_names(state.dropped_captains)}")

    pairs, seen = [], set()
    by_id = {s.id: s for s in state.available}
    for signup_id, partner in state.partners.items():
        if signup_id not in seen:
            seen.add(partner.id)
            pairs.append(f"{_rsn(by_id[signup_id])} + {_rsn(partner)}")
    lines.append(f"**Partners, always in the same team:** {', '.join(pairs) or 'none'}")
    if state.one_sided:
        asks = ", ".join(f"{_rsn(a)} → {_rsn(b)}" for a, b in state.one_sided)
        lines.append(f"**⚠️ Only one named the other, so not partners:** {asks}")
    if state.waiting:
        waiting = ", ".join(f"{_rsn(s)} → <@{s.partner_discord_user_id}>" for s in state.waiting)
        lines.append(f"**⚠️ Their partner isn't signed up:** {waiting}")
    if datetime.now(UTC) < state.competition.signup_deadline:
        lines += [
            "",
            f"⚠️ Signups are open until {format_dt(state.competition.signup_deadline, 'f')}. "
            "Anyone who signs up later can still be picked.",
        ]
    return discord.Embed(
        title="🎯 Teams & draft",
        description="\n".join(lines)[:4096],
        colour=discord.Colour.gold(),
    )


# --- Choosing players from a menu -------------------------------------------------


class _PlayerSelectView(ui.View):
    """A menu of players, with Previous/Next if they don't fit in one."""

    def __init__(
        self,
        options: list[discord.SelectOption],
        on_pick: Callable[[discord.Interaction, list[int]], Awaitable[None]],
        *,
        placeholder: str,
        max_values: int = 1,
    ) -> None:
        super().__init__(timeout=DRAFT_TTL)
        self.options = options
        self.on_pick = on_pick
        self.placeholder = placeholder
        self.max_values = max_values
        self.page = 0
        self.pages = max(-(-len(options) // _PER_PAGE), 1)
        self.select: ui.Select = ui.Select(row=0)
        self.select.callback = self._picked  # type: ignore[method-assign]
        if options:
            self.add_item(self.select)
        if self.pages == 1:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        self._show_page()

    def _show_page(self) -> None:
        start = self.page * _PER_PAGE
        options = self.options[start : start + _PER_PAGE]
        self.select.options = options
        self.select.max_values = max(min(self.max_values, len(options)), 1)
        page = f" ({self.page + 1}/{self.pages})" if self.pages > 1 else ""
        self.select.placeholder = self.placeholder + page
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == self.pages - 1

    async def _turn_page(self, interaction: discord.Interaction, step: int) -> None:
        self.page = min(max(self.page + step, 0), self.pages - 1)
        self._show_page()
        await interaction.response.edit_message(view=self)

    async def _picked(self, interaction: discord.Interaction) -> None:
        await self.on_pick(interaction, [int(value) for value in self.select.values])

    @ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await self._turn_page(interaction, -1)

    @ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction: discord.Interaction, _: ui.Button) -> None:
        await self._turn_page(interaction, 1)


# --- Manage → Teams & draft ---------------------------------------------------------


async def show_draft(
    interaction: discord.Interaction, competition_id: int, notice: str | None = None
) -> None:
    """Setup before the draft, or its controls once it's running. Caller checks the Host role."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    try:
        state = await _load(bot, competition_id)
    except InvalidInputError as exc:
        await reply(interaction, str(exc))
        return
    if state.started:
        embed = discord.Embed(
            title="🎯 Teams & draft",
            description="-# The draft has started. Picks are made with the buttons on the draft "
            "board.\n\n" + team_lines(state)[:3900],
            colour=discord.Colour.gold(),
        )
        view: ui.View = _RunningView(state)
    else:
        embed, view = setup_embed(state), SetupView(state)
    await reply(
        interaction,
        notice,
        embed=embed,
        view=view,
        ttl=DRAFT_TTL,
        allowed_mentions=discord.AllowedMentions.none(),
    )


async def show_captains(
    interaction: discord.Interaction, competition_id: int, notice: str | None = None
) -> None:
    """Who's captain, with a menu to change it. Caller checks the Host role."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    try:
        state = await _load(bot, competition_id)
    except InvalidInputError as exc:
        await reply(interaction, str(exc))
        return
    view = back_view(ManageButton, competition_id) if state.started else CaptainsView(state)
    await reply(interaction, notice, embed=captains_embed(state), view=view, ttl=DRAFT_TTL)


async def _change(
    interaction: discord.Interaction,
    competition_id: int,
    action: Callable[..., Awaitable[object]],
    *args,
    show: Callable[..., Awaitable[None]] = show_draft,
) -> None:
    """Do something Hosts-only to the draft, then show the updated screen."""
    if message := await host_denial(interaction):
        await reply(interaction, message)
        return
    bot: CompBot = interaction.client  # type: ignore[assignment]
    notice = None
    try:
        async with bot.session() as session:
            await action(session, competition_id, *args)
            await session.commit()
    except InvalidInputError as exc:
        notice = f"⚠️ {exc}"
    await show(interaction, competition_id, notice)


def _captains_toggle(state: DraftState, row: int) -> ui.Button:
    """Switch between only Hosts entering picks, and captains too (on their own turn)."""
    allowed = state.competition.captains_can_pick
    button: ui.Button = ui.Button(
        label=f"Captains can pick: {'on' if allowed else 'off'}",
        style=discord.ButtonStyle.success if allowed else discord.ButtonStyle.secondary,
        row=row,
    )

    async def toggle(interaction: discord.Interaction) -> None:
        await _change(
            interaction, state.competition.id, draft_svc.set_captains_can_pick, not allowed
        )

    button.callback = toggle  # type: ignore[method-assign]
    return button


class CaptainsView(_PlayerSelectView):
    """The menu lists the captains and who said yes or maybe; /captain finds everyone."""

    def __init__(self, state: DraftState) -> None:
        self.competition_id = state.competition.id
        options = []
        captains = {s.id for group in state.captains for s in group}
        for captain in [*(s for g in state.captains for s in g), *state.dropped_captains]:
            option = player_option(
                captain, state.partners.get(captain.id), "captain, choose to remove", stats=False
            )
            option.emoji = "👑"  # type: ignore[assignment]
            options.append(option)
        for preference, wish in (
            (CaptainPreference.YES, "wants to be captain"),
            (CaptainPreference.MAYBE, "maybe captain"),
        ):
            options += [
                player_option(s, state.partners.get(s.id), wish, stats=False)
                for s in state.available
                if s.captain is preference and s.id not in captains
            ]
        super().__init__(options, self._toggle, placeholder="Add or remove a captain…")
        back = back_button(ManageButton, self.competition_id)
        back.row = 2
        self.add_item(back)

    async def _toggle(self, interaction: discord.Interaction, ids: list[int]) -> None:
        await _change(
            interaction,
            self.competition_id,
            draft_svc.toggle_captain,
            ids[0],
            datetime.now(UTC),
            show=show_captains,
        )


class SetupView(ui.View):
    def __init__(self, state: DraftState) -> None:
        super().__init__(timeout=DRAFT_TTL)
        self.competition_id = state.competition.id
        if state.one_sided:
            self.link: ui.Select = ui.Select(
                placeholder="Make them partners anyway…",
                options=[
                    discord.SelectOption(
                        label=f"{a.osrs_username} → {b.osrs_username}", value=str(a.id)
                    )
                    for a, b in state.one_sided[:_PER_PAGE]
                ],
                row=0,
            )
            self.link.callback = self._link  # type: ignore[method-assign]
            self.add_item(self.link)
        self.start.disabled = len(state.captains) < 2
        captains = CaptainsButton(self.competition_id)
        captains.row = 1
        self.add_item(captains)
        self.add_item(_captains_toggle(state, row=1))
        back = back_button(ManageButton, self.competition_id)
        back.row = 2
        self.add_item(back)

    async def _link(self, interaction: discord.Interaction) -> None:
        await _change(
            interaction, self.competition_id, draft_svc.link_partners, int(self.link.values[0])
        )

    @ui.button(label="Start draft", style=discord.ButtonStyle.primary, emoji="🎲", row=1)
    async def start(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        await defer_reply(interaction)
        # The channel first: a draft without a board can't be used.
        channel = await _draft_channel(bot, interaction.guild_id)  # type: ignore[arg-type]
        if isinstance(channel, str):
            await show_draft(interaction, self.competition_id, channel)
            return
        try:
            async with bot.session() as session:
                await draft_svc.start_draft(
                    session, self.competition_id, by_id=interaction.user.id, now=datetime.now(UTC)
                )
                await session.commit()
        except InvalidInputError as exc:
            await show_draft(interaction, self.competition_id, f"⚠️ {exc}")
            return
        log.info("Draft of %s started by %s", self.competition_id, interaction.user)
        await show_draft(
            interaction, self.competition_id, await post_board(bot, self.competition_id)
        )


class _RunningView(ui.View):
    def __init__(self, state: DraftState) -> None:
        super().__init__(timeout=DRAFT_TTL)
        self.competition_id = state.competition.id
        self.add_item(_captains_toggle(state, row=0))
        back = back_button(ManageButton, self.competition_id)
        back.row = 1
        self.add_item(back)

    @ui.button(label="Post board again", style=discord.ButtonStyle.secondary, emoji="📌", row=0)
    async def repost(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        await defer_reply(interaction)
        await show_draft(
            interaction, self.competition_id, await post_board(bot, self.competition_id)
        )

    @ui.button(label="Reset draft", style=discord.ButtonStyle.danger, emoji="🗑️", row=1)
    async def reset(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await reply(
            interaction,
            "⚠️ **Reset the draft?**\nThe teams, all picks and the draft board are removed. The "
            "captains stay chosen, and starting again makes a new random order.",
            view=_ConfirmResetView(self.competition_id),
        )


class _ConfirmResetView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id
        self.add_item(back_button(DraftButton, competition_id))

    @ui.button(label="Reset draft", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        log.warning("Draft of %s reset by %s", self.competition_id, interaction.user)
        await defer_reply(interaction)
        await _change(interaction, self.competition_id, draft_svc.reset_draft)
        await _remove_tracked(bot, self.competition_id, BOARD_KIND)


# --- The board --------------------------------------------------------------------


async def _draft_channel(bot: CompBot, guild_id: int) -> discord.abc.Messageable | str:
    """The draft channel, or a warning if there isn't one."""
    config = await bot.guild_config(guild_id)
    if config is None:
        return f"⚠️ {NOT_CONFIGURED_MESSAGE}"
    if config.draft_channel_id is None:
        return (
            "⚠️ There's no draft channel yet. Make a private channel for Hosts and captains, then "
            "run `/init` and choose it as `draft_channel`."
        )
    channel = bot.get_channel(config.draft_channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        return "⚠️ I can't see the draft channel. Check my permissions, or choose it with `/init`."
    return channel


def board_view(state: DraftState) -> ui.View:
    view = ui.View(timeout=None)
    if state.turn is not None:
        view.add_item(PickButton(state.competition.id))
    if state.last_team is not None:
        view.add_item(UndoPickButton(state.competition.id, state.moves))
    if state.turn is None:
        view.add_item(AnnounceTeamsButton(state.competition.id))
    return view


async def _remove_tracked(
    bot: CompBot, competition_id: int, kind: str, *, keep: int | None = None
) -> None:
    """Delete this kind of message, except message id `keep`."""
    async with bot.session() as session:
        rows = await svc.tracked_messages(session, competition_id, kind)
    rows = [r for r in rows if r.message_id != keep]
    _, failed = await delete_messages(bot, [(r.channel_id, r.message_id) for r in rows])
    if rows and not failed:
        async with bot.session() as session:
            await svc.forget_messages(session, [r.id for r in rows])
            await session.commit()


async def post_board(bot: CompBot, competition_id: int) -> str:
    """Post the board at the bottom of the draft channel, replacing the old one.

    Returns the result for the Host."""
    state = await _load(bot, competition_id)
    channel = await _draft_channel(bot, state.competition.guild_id)
    if isinstance(channel, str):
        return channel
    try:
        message = await channel.send(embed=board_embed(state), view=board_view(state))
    except discord.HTTPException:
        log.exception("Failed to post the draft board")
        return "⚠️ I couldn't post the draft board (check my permissions in the draft channel)."
    await record_message(bot, state.competition, message, BOARD_KIND)
    await _remove_tracked(bot, competition_id, BOARD_KIND, keep=message.id)
    return f"🎯 The draft board is in <#{message.channel.id}>."


async def refresh_board(bot: CompBot, competition_id: int) -> None:
    """Show the current state on the board, if there is one."""
    async with bot.session() as session:
        boards = await svc.tracked_messages(session, competition_id, BOARD_KIND)
        if not boards:
            return
        state = await draft_svc.load_draft(session, competition_id)
    if not state.started:
        return
    for board in boards:
        channel = bot.get_partial_messageable(board.channel_id)
        try:
            await channel.get_partial_message(board.message_id).edit(
                embed=board_embed(state), view=board_view(state)
            )
        except discord.HTTPException:
            log.warning("Couldn't refresh draft board %s", board.message_id)


async def pick_denial(interaction: discord.Interaction, state: DraftState) -> str | None:
    """Hosts can always pick; captains only if that's switched on, and on their own turn."""
    denial = await host_denial(interaction)
    if denial is None:
        return None
    if not state.competition.captains_can_pick:
        return denial
    user_id = interaction.user.id
    if not any(c.discord_user_id == user_id for t in state.teams for c in t.captains):
        return "Only Hosts and captains can pick."
    now = state.turn
    if now and not any(c.discord_user_id == user_id for c in now.team.captains):
        return f"It's not your turn: {_team(now.team)} is picking."
    return None


async def show_picker(
    interaction: discord.Interaction, competition_id: int, notice: str | None = None
) -> None:
    """The private menu of players for the team on turn. After a pick (notice) it comes back
    for the next one, if this user can make that pick too."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    try:
        state = await _load(bot, competition_id)
    except InvalidInputError as exc:
        await reply(interaction, str(exc))
        return
    if denial := await pick_denial(interaction, state):
        await reply(interaction, notice or denial)
        return
    lines = [notice] if notice else []
    now = state.turn
    if now is None:
        lines.append("Everyone is in a team. A Host can now click **Announce teams** on the board.")
        await reply(interaction, "\n".join(lines))
        return
    lines.append(
        f"🎯 **{_team(now.team)}** has {_picks(now.picks)}.\n"
        "-# Choose them in one go, or one at a time. Partners come along and count as 2 picks. "
        "To type names instead: `/pick`."
    )
    moves = state.moves

    async def picked(interaction: discord.Interaction, signup_ids: list[int]) -> None:
        await make_pick(interaction, competition_id, signup_ids, moves)

    view = _PlayerSelectView(
        [player_option(s, state.comes_along(s)) for s in state.choices],
        picked,
        placeholder=f"{_picks(now.picks).capitalize()} for {now.team.name}…",
        max_values=now.picks,
    )
    await reply(interaction, "\n".join(lines), view=view, ttl=DRAFT_TTL)


async def make_pick(
    interaction: discord.Interaction,
    competition_id: int,
    signup_ids: list[int],
    moves: int,
    *,
    menu: bool = True,
) -> None:
    """Pick for the team on turn. menu: show the menu again for the next pick; /pick only
    says what happened, and who's next."""
    bot: CompBot = interaction.client  # type: ignore[assignment]
    await defer_reply(interaction)
    try:
        # They may have lost the turn (or the Host role) since the menu was opened.
        if denial := await pick_denial(interaction, await _load(bot, competition_id)):
            await reply(interaction, denial)
            return
        async with bot.session() as session:
            team, players = await draft_svc.pick(
                session, competition_id, signup_ids, moves=moves, by_id=interaction.user.id
            )
            await session.commit()
    except InvalidInputError as exc:
        if menu:
            await show_picker(interaction, competition_id, f"⚠️ {exc}")
        else:
            await reply(interaction, f"⚠️ {exc}")
        return
    names = ", ".join(p.osrs_username for p in players)
    log.info("Draft %s: %s to %s by %s", competition_id, names, team.name, interaction.user)
    await refresh_board(bot, competition_id)
    notice = f"✅ **{rsn_names(players)}** → {_team(team)}"
    if menu:
        await show_picker(interaction, competition_id, notice)
        return
    now = (await _load(bot, competition_id)).turn
    following = f"Now: {_team(now.team)}, {_picks(now.picks)}." if now else "The draft is complete."
    await reply(interaction, f"{notice}\n{following}", ttl=20)


class PickButton(ui.DynamicItem[ui.Button], template=r"draft:(?P<id>\d+):pick"):
    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Pick players",
                style=discord.ButtonStyle.primary,
                emoji="🎯",
                custom_id=f"draft:{competition_id}:pick",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await show_picker(interaction, self.competition_id)


class UndoPickButton(ui.DynamicItem[ui.Button], template=r"draft:(?P<id>\d+):undo:(?P<moves>\d+)"):
    """Hosts: take back the last pick. `moves` makes a double click undo only one."""

    def __init__(self, competition_id: int, moves: int) -> None:
        super().__init__(
            ui.Button(
                label="Undo last pick",
                style=discord.ButtonStyle.secondary,
                emoji="↩️",
                custom_id=f"draft:{competition_id}:undo:{moves}",
            )
        )
        self.competition_id = competition_id
        self.moves = moves

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]), int(match["moves"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        bot: CompBot = interaction.client  # type: ignore[assignment]
        await defer_reply(interaction)
        try:
            async with bot.session() as session:
                team, players = await draft_svc.undo_pick(
                    session, self.competition_id, moves=self.moves
                )
                await session.commit()
        except InvalidInputError as exc:
            await reply(interaction, f"⚠️ {exc}")
            return
        log.info("Draft %s: last pick undone by %s", self.competition_id, interaction.user)
        await refresh_board(bot, self.competition_id)
        await reply(
            interaction, f"↩️ Took **{rsn_names(players)}** back from {_team(team)}.", ttl=15
        )


class AnnounceTeamsButton(ui.DynamicItem[ui.Button], template=r"draft:(?P<id>\d+):announce"):
    def __init__(self, competition_id: int) -> None:
        super().__init__(
            ui.Button(
                label="Announce teams",
                style=discord.ButtonStyle.success,
                emoji="📣",
                custom_id=f"draft:{competition_id}:announce",
            )
        )
        self.competition_id = competition_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: ui.Button, match: re.Match[str], /
    ):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await reply(
            interaction,
            "📣 **Announce the teams?**\n-# Posts them in the public announcement channel. An "
            "earlier teams announcement is replaced.",
            view=_ConfirmAnnounceView(self.competition_id),
        )


class _ConfirmAnnounceView(ui.View):
    def __init__(self, competition_id: int) -> None:
        super().__init__(timeout=REPLY_TTL)
        self.competition_id = competition_id

    @ui.button(label="Announce teams", style=discord.ButtonStyle.success, emoji="📣")
    async def confirm(self, interaction: discord.Interaction, _: ui.Button) -> None:
        self.stop()  # A double click must not post them twice.
        if message := await host_denial(interaction):
            await reply(interaction, message)
            return
        await defer_reply(interaction)
        bot: CompBot = interaction.client  # type: ignore[assignment]
        result = await announce_teams(bot, self.competition_id)
        log.info("Teams of %s by %s: %s", self.competition_id, interaction.user, result)
        await reply(interaction, result, view=back_view(DraftButton, self.competition_id))


async def announce_teams(bot: CompBot, competition_id: int) -> str:
    """Post the teams publicly, replacing an earlier post. Returns the result for the Host."""
    try:
        state = await _load(bot, competition_id)
    except InvalidInputError as exc:
        return str(exc)
    if not state.started or state.turn is not None:
        return "The draft isn't finished."
    async with bot.session() as session:
        earlier = await svc.tracked_messages(session, competition_id, TEAMS_KIND)
    warning = await post_announcement(bot, state.competition, teams_embed(state), kind=TEAMS_KIND)
    if warning:
        return warning
    _, failed = await delete_messages(bot, [(m.channel_id, m.message_id) for m in earlier])
    if earlier and not failed:
        async with bot.session() as session:
            await svc.forget_messages(session, [m.id for m in earlier])
            await session.commit()
    return "📣 The teams are announced."
