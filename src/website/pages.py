"""What the website's pages show.

Everything here is public, so only copy over what players can already see in Discord's
public channels: never Discord ids, EHB guesses, captain answers, partners or drop-outs. The only
Discord names are those of donors.
The draft is in draft_page.py.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, Donation, Signup
from bot.domain import PUBLIC_KEY_ALPHABET, DonationKind, format_gp
from bot.services import competitions as svc
from bot.services.donations import SpotUse, list_donations, spot_users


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


def pool_size(gp: int) -> str:
    if gp >= 10_000_000:
        return "large"
    return "medium" if gp >= 100_000 else "small"


@dataclass(frozen=True)
class DonationView:
    amount: str
    size: str  # See pool_size.
    goal: str | None
    rsn: str | None  # The donor, if they're signed up.
    discord_name: str | None  # Only if there's no RSN.
    # Buy-in donations only:
    spots: int | None
    paid_for: list[str]  # OSRS usernames.
    paid_for_others: list[str]  # Players without a name on this page.
    spots_left: int


@dataclass(frozen=True)
class DonationGroup:
    title: str
    donations: list[DonationView]  # Largest first.


_GROUPS = {  # In the order they're shown.
    DonationKind.GOAL: "Prizes for a goal",
    DonationKind.PRIZE_POOL: "Prize pool",
    DonationKind.BUY_INS: "Buy-ins for players",
    DonationKind.CAPTAINS: "Buy-ins for captains",
}


def _donation_groups(
    donations: list[Donation], uses: dict[int, SpotUse], signups: list[Signup]
) -> list[DonationGroup]:
    names = {s.discord_user_id: s.osrs_username for s in signups}

    def view(donation: Donation) -> DonationView:
        use = uses.get(donation.id, SpotUse())
        rsn = names.get(donation.donor_discord_user_id)
        active = [s.osrs_username for s in use.signups if s.dropped_out_at is None]
        dropped = len(use.signups) - len(active)
        others = []
        if use.pending:
            others.append(f"{use.pending} not signed up yet")
        if dropped:
            others.append(f"{dropped} dropped out")
        return DonationView(
            amount=format_gp(donation.amount_gp),
            size=pool_size(donation.amount_gp),
            goal=donation.goal if donation.kind is DonationKind.GOAL else None,
            rsn=rsn,
            discord_name=None if rsn else donation.donor_name,
            spots=donation.spots if donation.kind.buys_in else None,
            paid_for=active,
            paid_for_others=others,
            spots_left=max((donation.spots or 0) - use.used, 0),
        )

    groups = []
    for kind, title in _GROUPS.items():
        found = sorted((d for d in donations if d.kind is kind), key=lambda d: -d.amount_gp)
        if found:
            groups.append(DonationGroup(title, [view(d) for d in found]))
    return groups


@dataclass(frozen=True)
class CompetitionPage:
    summary: CompetitionSummary
    draft_at: datetime | None
    draft_started: bool
    signup_deadline: datetime
    buy_in: str
    prize_pool: str
    pool_size: str  # small, medium or large: its colour, like coins in the game.
    donated: str | None
    donations: list[DonationGroup]
    # OSRS usernames, in signup order.
    bought_in: list[str]
    not_bought_in: list[str]
    now: datetime

    @property
    def signed_up(self) -> int:
        return len(self.bought_in) + len(self.not_bought_in)


def build_competition_page(
    competition: Competition,
    signups: list[Signup],
    donations: list[Donation],
    uses: dict[int, SpotUse],
    counts: svc.SignupCounts,
    now: datetime,
) -> CompetitionPage:
    return CompetitionPage(
        summary=CompetitionSummary.of(competition, now),
        draft_at=competition.draft_at,
        draft_started=competition.draft_started_at is not None,
        signup_deadline=competition.signup_deadline,
        buy_in=format_gp(competition.buy_in_gp),
        prize_pool=format_gp(counts.prize_pool_gp),
        pool_size=pool_size(counts.prize_pool_gp),
        donated=format_gp(counts.donations.total_gp) if counts.donations.count else None,
        donations=_donation_groups(donations, uses, signups),
        bought_in=[s.osrs_username for s in signups if s.bought_in_at is not None],
        not_bought_in=[s.osrs_username for s in signups if s.bought_in_at is None],
        now=now,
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
    donations = await list_donations(session, guild_id=guild_id, competition_id=competition.id)
    uses = await spot_users(session, [d.id for d in donations if d.kind.buys_in])
    return build_competition_page(competition, signups, donations, uses, counts, now)
