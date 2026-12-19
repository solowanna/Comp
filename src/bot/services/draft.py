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

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, Signup, Team, TeamMember
from bot.domain import InvalidInputError
from bot.draft_rules import turn

MAX_TEAMS = 25


@dataclass
class DraftTeam:
    id: int
    chosen: Signup  # The captain the Hosts chose.
    captains: list[Signup] = field(default_factory=list)  # Active ones.
    players: list[Signup] = field(default_factory=list)  # Active, captains included.

    @property
    def name(self) -> str:
        names = [c.osrs_username for c in self.captains] or [self.chosen.osrs_username]
        return f"Team {' & '.join(names)}"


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
        t.id: DraftTeam(id=t.id, chosen=by_id[t.captain_signup_id])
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


async def toggle_captain(
    session: AsyncSession, competition_id: int, signup_id: int, now: datetime
) -> bool:
    """Choose a player as captain (their partner is captain too), or undo that for someone who
    already is. Before the draft starts. Returns whether they're captain now."""
    state = await _lock_setup(session, competition_id)
    for group in [*state.captains, *([s] for s in state.dropped_captains)]:
        if signup_id in {s.id for s in group}:
            for signup in group:
                signup.captain_chosen_at = None
            await session.flush()
            return False
    signup = next((s for s in state.available if s.id == signup_id), None)
    if signup is None:
        raise InvalidInputError("This player isn't signed up anymore.")
    if len(state.captains) >= MAX_TEAMS:
        raise InvalidInputError(f"There can be at most {MAX_TEAMS} teams.")
    signup.captain_chosen_at = now
    await session.flush()
    return True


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


async def set_captains_can_pick(session: AsyncSession, competition_id: int, allowed: bool) -> None:
    state = await _lock(session, competition_id)
    state.competition.captains_can_pick = allowed
    await session.flush()


async def start_draft(
    session: AsyncSession, competition_id: int, *, by_id: int, now: datetime
) -> None:
    """Make the teams, in random order, with their captains in them."""
    state = await _lock_setup(session, competition_id)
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
            session.add(TeamMember(team_id=team.id, signup_id=captain.id, added_by_id=by_id))
            await session.flush()  # One by one: players are listed in id order.
    state.competition.draft_started_at = now
    await session.flush()


async def pick(
    session: AsyncSession, competition_id: int, signup_ids: list[int], *, moves: int, by_id: int
) -> tuple[DraftTeam, list[Signup]]:
    """Put players (and their partners) in the team on turn, up to its picks for this turn.

    moves: DraftState.moves when the list was shown. If someone picked or undid something in
    the meantime, another team may be on turn, so it's refused.
    """
    state = await _lock(session, competition_id)
    now = state.turn
    if now is None:
        raise InvalidInputError("There's nothing to pick right now.")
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
    if len(picked) > now.picks and not (now.picks == 1 and len(signup_ids) == 1):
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
                added_by_id=by_id,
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
