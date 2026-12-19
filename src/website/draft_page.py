"""The draft: the public page, and the controls on the secret page.

DraftPage is public: OSRS usernames and teams, nothing else. DraftControls is only for the
secret page (/draft/<key>), and adds what's needed to run it. Both show players by name only:
no EHB, tier or buy-in.
"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs

from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Signup
from bot.domain import PUBLIC_KEY_ALPHABET, InvalidInputError
from bot.draft_rules import describe_sizes
from bot.services import competitions as svc
from bot.services import draft as draft_svc
from bot.services.draft import DraftState, DraftTeam

CAPES = 12  # Team colours in style.css (.cape-0 and up); more teams than that share them.


@dataclass(frozen=True)
class TeamView:
    name: str
    cape: int
    captains: list[str]
    players: list[str]  # Without the captains, in the order they were picked.
    picking: bool
    newest: list[str]  # The last pick, if it was this team's.

    @property
    def size(self) -> int:
        return len(self.captains) + len(self.players)


@dataclass(frozen=True)
class DraftPage:
    key: str
    name: str
    draft_at: datetime | None
    started: bool
    round: int | None  # None before the start and when it's complete.
    picking: str | None
    picking_cape: int
    picks: int
    next_team: str | None
    last_pick: list[str]  # Empty before the first pick.
    last_team: str | None
    last_cape: int
    teams: list[TeamView]
    left: list[list[str]]  # Partners together, see _grouped.

    @property
    def left_count(self) -> int:
        return sum(len(group) for group in self.left)

    @property
    def complete(self) -> bool:
        return self.started and self.round is None


def _names(signups: list[Signup]) -> list[str]:
    return [s.osrs_username for s in signups]


def _grouped(state: DraftState, signups: list[Signup]) -> list[list[Signup]]:
    """Partners first, as pairs, then everyone else; both in alphabetical order."""
    groups, seen = [], set()
    for signup in sorted(signups, key=lambda s: s.osrs_username.lower()):
        if signup.id in seen:
            continue  # Already listed with their partner.
        partner = state.comes_along(signup)
        group = [signup, partner] if partner else [signup]
        seen |= {s.id for s in group}
        groups.append(group)
    return sorted(groups, key=len, reverse=True)  # Stable: keeps the alphabetical order.


def build_draft_page(state: DraftState) -> DraftPage:
    now = state.turn

    def cape(team: DraftTeam) -> int:
        return state.teams.index(team) % CAPES

    def team_view(team: DraftTeam) -> TeamView:
        captains = {c.id for c in team.captains}
        return TeamView(
            name=team.name,
            cape=cape(team),
            captains=_names(team.captains),
            players=_names([p for p in team.players if p.id not in captains]),
            picking=now is not None and now.team is team,
            newest=_names(state.last_pick) if state.last_team is team else [],
        )

    return DraftPage(
        key=state.competition.public_key,
        name=state.competition.name,
        draft_at=state.competition.draft_at,
        started=state.started,
        round=now.round if now else None,
        picking=now.team.name if now else None,
        picking_cape=cape(now.team) if now else 0,
        picks=now.picks if now else 0,
        next_team=state.next_team.name if state.next_team else None,
        last_pick=_names(state.last_pick),
        last_team=state.last_team.name if state.last_team else None,
        last_cape=cape(state.last_team) if state.last_team else 0,
        teams=[team_view(t) for t in state.teams],
        left=[_names(g) for g in _grouped(state, state.available)] if state.started else [],
    )


@dataclass(frozen=True)
class Choice:
    """A player, or two partners as one choice."""

    id: int  # One of the two is enough: draft_svc.pick adds their partner.
    names: list[str]

    @property
    def picks(self) -> int:
        return len(self.names)


@dataclass(frozen=True)
class DraftControls:
    page: DraftPage
    moves: int  # Sent back with every action: refused if the draft changed in the meantime.
    choices: list[Choice]
    # Before the start:
    signups_close_at: datetime | None  # None: closed already, or no draft date yet.
    players: int
    sizes: str | None  # None: not enough captains yet.
    captains: list[str]
    dropped_captains: list[str]
    partners: list[str]
    # (signup id, who asked, for whom, whether they can be linked: not if that one is taken)
    one_sided: list[tuple[int, str, str, bool]]
    waiting: list[str]


def _choices(state: DraftState) -> list[Choice]:
    return [Choice(id=g[0].id, names=_names(g)) for g in _grouped(state, state.choices)]


@dataclass(frozen=True)
class CaptainControls:
    """A captain's secret page (/captain/<key>): the public page, plus picking on their turn."""

    page: DraftPage
    captains: list[str]
    team: str | None  # None before the start.
    moves: int
    choices: list[Choice]  # Empty when it's not their turn.


def build_captain_controls(state: DraftState, signup_id: int) -> CaptainControls | None:
    """None if they aren't captain anymore."""
    if not draft_svc.is_active_captain(state, signup_id):
        return None
    team = next((t for t in state.teams if any(c.id == signup_id for c in t.captains)), None)
    group = (
        team.captains if team else next(g for g in state.captains for c in g if c.id == signup_id)
    )
    now = state.turn
    my_turn = now is not None and now.team is team
    return CaptainControls(
        page=build_draft_page(state),
        captains=_names(group),
        team=team.name if team else None,
        moves=state.moves,
        choices=_choices(state) if my_turn else [],
    )


def build_draft_controls(state: DraftState, now: datetime) -> DraftControls:
    closes_at = state.competition.signups_close_at
    by_id = {s.id: s for s in state.available}
    pairs = [(by_id[i], p) for i, p in state.partners.items() if i in by_id and i < p.id]
    teams = len(state.captains)
    return DraftControls(
        page=build_draft_page(state),
        moves=state.moves,
        choices=_choices(state),
        signups_close_at=closes_at if closes_at and now < closes_at else None,
        players=state.players,
        sizes=describe_sizes(state.players, teams) if teams >= 2 else None,
        captains=[" & ".join(_names(group)) for group in state.captains],
        dropped_captains=_names(state.dropped_captains),
        partners=[f"{a.osrs_username} & {b.osrs_username}" for a, b in pairs],
        one_sided=[
            (a.id, a.osrs_username, b.osrs_username, b.id not in state.partners)
            for a, b in state.one_sided
        ],
        waiting=_names(state.waiting),
    )


async def load_draft_page(session: AsyncSession, *, guild_id: int, key: str) -> DraftPage | None:
    if not set(key) <= set(PUBLIC_KEY_ALPHABET):
        return None
    competition = await svc.get_competition_by_key(session, guild_id=guild_id, public_key=key)
    if competition is None:
        return None
    return build_draft_page(await draft_svc.load_draft(session, competition.id))


async def load_draft_controls(
    session: AsyncSession, competition_id: int, *, now: datetime
) -> DraftControls:
    return build_draft_controls(await draft_svc.load_draft(session, competition_id), now)


async def load_captain_controls(
    session: AsyncSession, competition_id: int, signup_id: int
) -> CaptainControls | None:
    return build_captain_controls(await draft_svc.load_draft(session, competition_id), signup_id)


def _read_form(body: bytes) -> tuple[str, int, list[int]]:
    """(action, moves, signup ids) of a form on a secret page."""
    try:
        form = parse_qs(body.decode(), max_num_fields=50)
        action = form.get("action", [""])[0]
        moves = int(form.get("moves", ["-1"])[0])
        ids = [int(value) for value in form.get("player", [])]
    except ValueError as exc:
        raise InvalidInputError("That didn't work. Reload the page and try again.") from exc
    # Larger numbers don't fit in the database's id column.
    if any(not 0 < i < 2**31 for i in ids):
        raise InvalidInputError("That player doesn't exist.")
    return action, moves, ids


async def run_captain_action(
    session: AsyncSession, competition_id: int, signup_id: int, body: bytes
) -> None:
    """Captains can only pick, and only on their team's turn. Caller commits."""
    action, moves, ids = _read_form(body)
    if action != "pick":
        raise InvalidInputError("Only a Host can do that.")
    await draft_svc.pick(session, competition_id, ids, moves=moves, captain_id=signup_id)


async def run_action(
    session: AsyncSession, competition_id: int, body: bytes, *, now: datetime
) -> None:
    """Do what a form on the Hosts' secret page asks for. Caller commits."""
    action, moves, ids = _read_form(body)
    match action:
        case "start":
            await draft_svc.start_draft(session, competition_id, now=now)
        case "pick":
            await draft_svc.pick(session, competition_id, ids, moves=moves)
        case "undo":
            await draft_svc.undo_pick(session, competition_id, moves=moves)
        case "reset":
            await draft_svc.reset_draft(session, competition_id)
        case "link" if ids:
            await draft_svc.link_partners(session, competition_id, ids[0])
        case _:
            raise InvalidInputError("That didn't work. Reload the page and try again.")
