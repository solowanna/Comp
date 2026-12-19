"""Teams and the draft. Takes an AsyncSession; caller commits.

Hosts choose captains (Signup.captain_chosen_at), often long before the draft; a captain's
partner is automatically captain too. Starting the draft makes a Team for each captain (with
their partner), in random order.
Who's on turn follows from the team sizes (draft_rules.turn). Dropped-out players don't count
anywhere, but keep their place in the database in case they come back.
"""

import random
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, Signup, Team, TeamMember
from bot.domain import DRAFT_KEY_RE, InvalidInputError, new_draft_key
from bot.draft_rules import turn

MAX_TEAMS = 25


@dataclass
class DraftTeam:
    id: int
    number: int  # 1, 2, ... in draft order.
    chosen: Signup  # The captain the Hosts chose.
    captains: list[Signup] = field(default_factory=list)  # Active ones.
    players: list[Signup] = field(default_factory=list)  # Active, captains included.

    @property
    def name(self) -> str:
        return f"Team {self.number}"


@dataclass(frozen=True)
class TeamTurn:
    round: int
    team: DraftTeam
    picks: int


@dataclass
class DraftState:
    competition: Competition
    captains: list[list[Signup]]  # Chosen, each with their partner: one group per team.
    dropped_captains: list[Signup]  # Chosen, but dropped out since.
    teams: list[DraftTeam]  # In draft order. Empty until the draft starts.
    available: list[Signup]  # Active and not in a team, in signup order.
    partners: dict[int, Signup]  # signup id -> partner, when both named each other.
    one_sided: list[tuple[Signup, Signup]]  # (who asked, for whom): not named back.
    waiting: list[Signup]  # Named a partner who isn't signed up.
    moves: int  # Players placed so far: changes with every pick and undo.
    last_pick: list[Signup]
    last_team: DraftTeam | None
    last_number: int

    @property
    def started(self) -> bool:
        return self.competition.draft_started_at is not None

    @property
    def players(self) -> int:
        return len(self.available) + sum(len(t.players) for t in self.teams)

    def _turn(self, sizes: list[int]) -> TeamTurn | None:
        found = turn(sizes, self.players) if self.started else None
        return TeamTurn(found.round, self.teams[found.team], found.picks) if found else None

    @property
    def turn(self) -> TeamTurn | None:
        """Who picks now; None before the start and when everyone is in a team."""
        return self._turn([len(t.players) for t in self.teams])

    @property
    def next_team(self) -> DraftTeam | None:
        now = self.turn
        if now is None:
            return None
        following = self._turn([len(t.players) + now.picks * (t is now.team) for t in self.teams])
        return following.team if following else None

    def comes_along(self, signup: Signup) -> Signup | None:
        """The partner who joins the team together with this player."""
        partner = self.partners.get(signup.id)
        return partner if partner and any(p.id == partner.id for p in self.available) else None

    @property
    def choices(self) -> list[Signup]:
        """Who can be picked now: partners need 2 picks, unless only partners are left."""
        now = self.turn
        if now is None:
            return []
        fitting = [s for s in self.available if now.picks >= 2 or self.comes_along(s) is None]
        return fitting or self.available


def captain_groups(active: list[Signup], partners: dict[int, Signup]) -> list[list[Signup]]:
    """The chosen captains in the order they were chosen, each together with their partner."""
    chosen = [s for s in active if s.captain_chosen_at is not None]
    groups, seen = [], set()
    for signup in sorted(chosen, key=lambda s: (s.captain_chosen_at, s.id)):
        if signup.id in seen:
            continue  # Their partner was chosen too.
        partner = partners.get(signup.id)
        group = [signup, partner] if partner else [signup]
        seen |= {s.id for s in group}
        groups.append(group)
    return groups


async def load_draft(session: AsyncSession, competition_id: int) -> DraftState:
    competition = await session.get(Competition, competition_id)
    if competition is None:
        raise InvalidInputError("This competition no longer exists.")
    signups = list(
        await session.scalars(
            select(Signup)
            .where(Signup.competition_id == competition_id)
            .order_by(Signup.created_at, Signup.id)
        )
    )
    by_id = {s.id: s for s in signups}
    active = [s for s in signups if s.dropped_out_at is None]
    by_user = {s.discord_user_id: s for s in active}

    partners, one_sided, waiting = {}, [], []
    for signup in active:
        if signup.partner_discord_user_id is None:
            continue
        other = by_user.get(signup.partner_discord_user_id)
        if other is None:
            waiting.append(signup)
        elif other.partner_discord_user_id == signup.discord_user_id:
            partners[signup.id] = other
        else:
            one_sided.append((signup, other))

    teams = {
        t.id: DraftTeam(id=t.id, number=t.position + 1, chosen=by_id[t.captain_signup_id])
        for t in await session.scalars(
            select(Team).where(Team.competition_id == competition_id).order_by(Team.position)
        )
    }
    members = list(
        await session.scalars(
            select(TeamMember).where(TeamMember.team_id.in_(teams)).order_by(TeamMember.id)
        )
    )
    last_number = max((m.pick_number or 0 for m in members), default=0)
    last_pick, last_team = [], None
    for member in members:
        signup, team = by_id[member.signup_id], teams[member.team_id]
        if signup.dropped_out_at is None:
            team.players.append(signup)
            if member.pick_number is None:
                team.captains.append(signup)
        if last_number and member.pick_number == last_number:
            last_pick.append(signup)
            last_team = team

    placed = {m.signup_id for m in members}
    return DraftState(
        competition=competition,
        captains=captain_groups(active, partners),
        dropped_captains=[
            s for s in signups if s.captain_chosen_at is not None and s.dropped_out_at is not None
        ],
        teams=list(teams.values()),
        available=[s for s in active if s.id not in placed],
        partners=partners,
        one_sided=one_sided,
        waiting=waiting,
        moves=len(members),
        last_pick=last_pick,
        last_team=last_team,
        last_number=last_number,
    )


async def get_draft_key(session: AsyncSession, competition_id: int, *, renew: bool = False) -> str:
    """The secret key of the draft page; made the first time. renew: replace it, so the old
    link stops working."""
    competition = await session.get(Competition, competition_id, with_for_update=True)
    if competition is None:
        raise InvalidInputError("This competition no longer exists.")
    if competition.draft_key is None or renew:
        competition.draft_key = new_draft_key()
        await session.flush()
    return competition.draft_key


async def get_competition_id_by_draft_key(
    session: AsyncSession, *, guild_id: int, key: str
) -> int | None:
    if not DRAFT_KEY_RE.fullmatch(key):
        return None
    return await session.scalar(
        select(Competition.id).where(Competition.guild_id == guild_id, Competition.draft_key == key)
    )


async def _lock(session: AsyncSession, competition_id: int) -> DraftState:
    """The current draft; other changes to it wait until this one is committed."""
    await session.execute(
        select(Competition.id).where(Competition.id == competition_id).with_for_update()
    )
    return await load_draft(session, competition_id)


async def _lock_setup(session: AsyncSession, competition_id: int) -> DraftState:
    state = await _lock(session, competition_id)
    if state.started:
        raise InvalidInputError("The draft has already started. Reset it to change this.")
    return state


@dataclass(frozen=True)
class CaptainLink:
    names: list[str]  # The captain, and their partner if they have one.
    team: DraftTeam | None  # None before the draft.
    key: str


async def get_captain_links(
    session: AsyncSession, competition_id: int, *, renew: bool = False
) -> list[CaptainLink]:
    """One secret key per team, made the first time. renew: replace them all."""
    state = await _lock(session, competition_id)
    if renew:
        await session.execute(
            update(Signup)
            .where(Signup.competition_id == competition_id)
            .values(captain_key=None)
            .execution_options(synchronize_session="fetch")
        )
    teams: list[tuple[list[Signup], DraftTeam | None]] = (
        [(t.captains, t) for t in state.teams if t.captains]
        if state.started
        else [(group, None) for group in state.captains]
    )
    links = []
    for captains, team in teams:
        holder = next((c for c in captains if c.captain_key), captains[0])
        if holder.captain_key is None:
            holder.captain_key = new_draft_key()
        names = [c.osrs_username for c in captains]
        links.append(CaptainLink(names=names, team=team, key=holder.captain_key))
    await session.flush()
    return links


async def get_captain_by_key(
    session: AsyncSession, *, guild_id: int, key: str
) -> tuple[int, int] | None:
    """(competition id, signup id) of the captain with this link. Whether they're still
    captain follows from the draft: see is_active_captain."""
    if not DRAFT_KEY_RE.fullmatch(key):
        return None
    row = (
        await session.execute(
            select(Signup.competition_id, Signup.id)
            .join(Competition, Competition.id == Signup.competition_id)
            .where(Competition.guild_id == guild_id, Signup.captain_key == key)
        )
    ).first()
    return (row[0], row[1]) if row else None


def is_active_captain(state: DraftState, signup_id: int) -> bool:
    groups = [t.captains for t in state.teams] if state.started else state.captains
    return any(c.id == signup_id for group in groups for c in group)


async def set_captain(
    session: AsyncSession, competition_id: int, signup_id: int, *, captain: bool, now: datetime
) -> None:
    """Choose a player as captain (their partner is captain too), or undo that. Before the
    draft starts. Nothing happens if it's already so, e.g. after a double click."""
    state = await _lock_setup(session, competition_id)
    groups = [*state.captains, *([s] for s in state.dropped_captains)]
    group = next((g for g in groups if signup_id in {s.id for s in g}), None)
    if not captain:
        for signup in group or []:
            signup.captain_chosen_at = None
            signup.captain_key = None  # Their link stops working.
        await session.flush()
        return
    if group is not None:
        return
    signup = next((s for s in state.available if s.id == signup_id), None)
    if signup is None:
        raise InvalidInputError("This player isn't signed up anymore.")
    if len(state.captains) >= MAX_TEAMS:
        raise InvalidInputError(f"There can be at most {MAX_TEAMS} teams.")
    signup.captain_chosen_at = now
    await session.flush()


async def link_partners(session: AsyncSession, competition_id: int, signup_id: int) -> None:
    """Host action: make a one-sided partner choice count, by naming them back."""
    state = await _lock_setup(session, competition_id)
    request = next(((a, b) for a, b in state.one_sided if a.id == signup_id), None)
    if request is None:
        raise InvalidInputError("This partner choice was already changed.")
    asked, other = request
    if current := state.partners.get(other.id):
        raise InvalidInputError(
            f"{other.osrs_username} and {current.osrs_username} already named each other."
        )
    other.partner_discord_user_id = asked.discord_user_id
    await session.flush()


async def start_draft(session: AsyncSession, competition_id: int, *, now: datetime) -> None:
    """Make the teams, in random order, with their captains in them."""
    state = await _lock_setup(session, competition_id)
    if state.competition.draft_at is None:
        raise InvalidInputError("Set the draft date in Discord first (Manage, then Set draft).")
    if now < state.competition.signup_deadline:  # New players would join halfway.
        raise InvalidInputError("Signups are still open. Start the draft once they've closed.")
    if len(state.captains) < 2:
        raise InvalidInputError("Choose at least 2 captains first.")
    if sum(len(group) for group in state.captains) >= state.players:
        raise InvalidInputError("There's nobody to pick: all players are captains.")

    groups = random.sample(state.captains, len(state.captains))
    for position, group in enumerate(groups):
        team = Team(competition_id=competition_id, captain_signup_id=group[0].id, position=position)
        session.add(team)
        await session.flush()
        for captain in group:
            session.add(TeamMember(team_id=team.id, signup_id=captain.id))
            await session.flush()  # One by one: players are listed in id order.
    state.competition.draft_started_at = now
    await session.flush()


async def pick(
    session: AsyncSession,
    competition_id: int,
    signup_ids: list[int],
    *,
    moves: int,
    captain_id: int | None = None,
) -> tuple[DraftTeam, list[Signup]]:
    """Put players (and their partners) in the team on turn, up to its picks for this turn.

    moves: DraftState.moves when the list was shown. If someone picked or undid something in
    the meantime, another team may be on turn, so it's refused.
    captain_id: signup of the captain who picks: only on their own team's turn. None: a Host.
    """
    state = await _lock(session, competition_id)
    now = state.turn
    if now is None:
        raise InvalidInputError("There's nothing to pick right now.")
    if captain_id is not None and all(c.id != captain_id for c in now.team.captains):
        raise InvalidInputError("It's not your team's turn.")
    if state.moves != moves:
        raise InvalidInputError("The draft changed in the meantime, so nothing was picked.")
    choices = {s.id: s for s in state.choices}
    picked: dict[int, Signup] = {}
    for signup_id in signup_ids:
        signup = choices.get(signup_id)
        if signup is None:
            raise InvalidInputError("This player can't be picked now.")
        picked[signup.id] = signup
        if partner := state.comes_along(signup):
            picked[partner.id] = partner
    # Over the limit is only fine for one pair of partners when nobody else is left.
    pair = len(picked) == 2 and state.comes_along(next(iter(picked.values()))) is not None
    if not picked:
        raise InvalidInputError("Choose a player first.")
    if len(picked) > now.picks and not (now.picks == 1 and pair):
        raise InvalidInputError(
            f"That's {len(picked)} players, because partners come along, but there are only "
            f"{now.picks} picks. Nothing was picked."
        )
    for signup in picked.values():
        session.add(
            TeamMember(
                team_id=now.team.id,
                signup_id=signup.id,
                pick_number=state.last_number + 1,
            )
        )
        await session.flush()
    return now.team, list(picked.values())


async def undo_pick(
    session: AsyncSession, competition_id: int, *, moves: int
) -> tuple[DraftTeam, list[Signup]]:
    """Take back the last pick: everyone who was chosen in one go."""
    state = await _lock(session, competition_id)
    if state.moves != moves:
        raise InvalidInputError("The draft changed in the meantime, so nothing was undone.")
    if state.last_team is None:
        raise InvalidInputError("There's no pick to undo.")
    await session.execute(
        delete(TeamMember).where(TeamMember.signup_id.in_([s.id for s in state.last_pick]))
    )
    return state.last_team, state.last_pick


async def reset_draft(session: AsyncSession, competition_id: int) -> None:
    """Throw away the teams and all picks; the chosen captains stay captain."""
    state = await _lock(session, competition_id)
    await session.execute(delete(Team).where(Team.competition_id == competition_id))
    state.competition.draft_started_at = None
    await session.flush()
