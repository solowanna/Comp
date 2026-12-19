"""What the website's pages show.

Everything here is public, so only copy over what players can already see in Discord's
public channels: never Discord ids, EHB guesses, captain answers, partners or drop-outs.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, Signup
from bot.domain import PUBLIC_KEY_ALPHABET, format_gp
from bot.services import competitions as svc


def status(competition: Competition, now: datetime) -> str:
    if now >= competition.ends_at:
        return "Ended"
    if now >= competition.starts_at:
        return "Running now"
    if now >= competition.signup_deadline:
        return "Signups closed"
    return "Signups open"


@dataclass(frozen=True)
class CompetitionSummary:
    key: str
    name: str
    status: str
    starts_at: datetime
    ends_at: datetime

    @classmethod
    def of(cls, competition: Competition, now: datetime) -> "CompetitionSummary":
        return cls(
            key=competition.public_key,
            name=competition.name,
            status=status(competition, now),
            starts_at=competition.starts_at,
            ends_at=competition.ends_at,
        )


@dataclass(frozen=True)
class CompetitionPage:
    summary: CompetitionSummary
    draft_at: datetime | None
    signup_deadline: datetime
    buy_in: str
    prize_pool: str
    donated: str | None
    # OSRS usernames, in signup order.
    bought_in: list[str]
    not_bought_in: list[str]

    @property
    def signed_up(self) -> int:
        return len(self.bought_in) + len(self.not_bought_in)


def build_competition_page(
    competition: Competition, signups: list[Signup], counts: svc.SignupCounts, now: datetime
) -> CompetitionPage:
    return CompetitionPage(
        summary=CompetitionSummary.of(competition, now),
        draft_at=competition.draft_at,
        signup_deadline=competition.signup_deadline,
        buy_in=format_gp(competition.buy_in_gp),
        prize_pool=format_gp(counts.prize_pool_gp),
        donated=format_gp(counts.donations.total_gp) if counts.donations.count else None,
        bought_in=[s.osrs_username for s in signups if s.bought_in_at is not None],
        not_bought_in=[s.osrs_username for s in signups if s.bought_in_at is None],
    )


async def load_competitions(
    session: AsyncSession, *, guild_id: int, now: datetime
) -> list[CompetitionSummary]:
    competitions = await svc.list_competitions(session, guild_id=guild_id)
    return [CompetitionSummary.of(c, now) for c in competitions]


async def load_competition_page(
    session: AsyncSession, *, guild_id: int, key: str, now: datetime
) -> CompetitionPage | None:
    key = key.lower()
    if not set(key) <= set(PUBLIC_KEY_ALPHABET):
        return None
    competition = await svc.get_competition_by_key(session, guild_id=guild_id, public_key=key)
    if competition is None:
        return None
    signups = await svc.active_signups(session, competition.id)
    counts = await svc.signup_counts(session, competition.id)
    return build_competition_page(competition, signups, counts, now)
