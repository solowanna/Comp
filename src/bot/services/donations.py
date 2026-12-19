"""Donations recorded by Hosts. Takes an AsyncSession; caller commits.

A donation belongs to a competition, or (competition_id NULL) is held for the guild's next
one: create_competition assigns held donations. Buy-in donations have `spots`, used by
Signups (bought_in_donation_id) and PendingBuyIns (donation_id) that Hosts assign them to.
"""

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import CompetitionMessage, Donation, PendingBuyIn, Signup
from bot.domain import DonationKind, InvalidInputError

MAX_GOAL_LENGTH = 100
DONOR_MESSAGE_KIND = "donor"  # CompetitionMessage.kind of a donor's own public message.


def _scope(guild_id: int, competition_id: int | None):
    """Donations of a competition, or the guild's held ones when competition_id is None."""
    if competition_id is None:
        return (Donation.guild_id == guild_id, Donation.competition_id.is_(None))
    return (Donation.guild_id == guild_id, Donation.competition_id == competition_id)


async def add_donation(
    session: AsyncSession,
    *,
    guild_id: int,
    competition_id: int | None,
    donor_discord_user_id: int,
    donor_name: str | None = None,
    amount_gp: int,
    kind: DonationKind,
    goal: str | None,
    spots: int | None,
    by_id: int,
) -> Donation:
    """Record a donation. `goal` is required for goal prizes, `spots` for buy-in donations;
    each is ignored for the other kinds."""
    goal = (goal or "").strip() or None
    if kind is DonationKind.GOAL:
        if goal is None:
            raise InvalidInputError("Fill in the goal (e.g. MVP or Most Vorkath KC).")
        if len(goal) > MAX_GOAL_LENGTH:
            raise InvalidInputError(f"The goal can be at most {MAX_GOAL_LENGTH} characters.")
    else:
        goal = None
    if kind.buys_in:
        if spots is None:
            raise InvalidInputError("Fill in how many people this donation buys in.")
    else:
        spots = None
    donation = Donation(
        guild_id=guild_id,
        competition_id=competition_id,
        donor_discord_user_id=donor_discord_user_id,
        donor_name=donor_name,
        amount_gp=amount_gp,
        kind=kind,
        goal=goal,
        spots=spots,
        created_by_id=by_id,
    )
    session.add(donation)
    await session.flush()
    return donation


async def list_donations(
    session: AsyncSession, *, guild_id: int, competition_id: int | None
) -> list[Donation]:
    """A competition's donations (or the held ones), oldest first."""
    rows = await session.scalars(
        select(Donation).where(*_scope(guild_id, competition_id)).order_by(Donation.created_at)
    )
    return list(rows.all())


async def donor_donations(
    session: AsyncSession, *, competition_id: int, donor_discord_user_id: int
) -> list[Donation]:
    """One donor's donations in a competition, oldest first (for their public message)."""
    rows = await session.scalars(
        select(Donation)
        .where(
            Donation.competition_id == competition_id,
            Donation.donor_discord_user_id == donor_discord_user_id,
        )
        .order_by(Donation.created_at)
    )
    return list(rows.all())


async def spots_used(session: AsyncSession, donation_ids: list[int]) -> dict[int, int]:
    """How many spots of each buy-in donation are assigned (signups + pending buy-ins)."""
    used = dict.fromkeys(donation_ids, 0)
    if not donation_ids:
        return used
    for column in (Signup.bought_in_donation_id, PendingBuyIn.donation_id):
        rows = await session.execute(
            select(column, func.count()).where(column.in_(donation_ids)).group_by(column)
        )
        for donation_id, count in rows.all():
            used[donation_id] += count
    return used


@dataclass
class SpotUse:
    """Who a buy-in donation paid for."""

    signups: list[Signup] = field(default_factory=list)  # Dropped-out ones too.
    pending: int = 0  # Players who haven't signed up yet.

    @property
    def used(self) -> int:
        return len(self.signups) + self.pending


async def spot_users(session: AsyncSession, donation_ids: list[int]) -> dict[int, SpotUse]:
    """Like spots_used, with the players."""
    uses = {donation_id: SpotUse() for donation_id in donation_ids}
    if not donation_ids:
        return uses
    for signup in await session.scalars(
        select(Signup)
        .where(Signup.bought_in_donation_id.in_(donation_ids))
        .order_by(Signup.bought_in_at, Signup.id)
    ):
        uses[signup.bought_in_donation_id].signups.append(signup)  # type: ignore[index]
    for donation_id in await session.scalars(
        select(PendingBuyIn.donation_id).where(PendingBuyIn.donation_id.in_(donation_ids))
    ):
        uses[donation_id].pending += 1  # type: ignore[index]
    return uses


async def free_spots(session: AsyncSession, donation: Donation) -> int:
    if not donation.kind.buys_in or donation.spots is None:
        return 0
    used = await spots_used(session, [donation.id])
    return max(donation.spots - used[donation.id], 0)


async def buy_in_donations_with_spots(
    session: AsyncSession, *, guild_id: int, competition_id: int | None
) -> list[tuple[Donation, int]]:
    """Buy-in donations that still have free spots, with how many: for /buyin's choices."""
    donations = [
        d
        for d in await list_donations(session, guild_id=guild_id, competition_id=competition_id)
        if d.kind.buys_in
    ]
    used = await spots_used(session, [d.id for d in donations])
    return [(d, d.spots - used[d.id]) for d in donations if (d.spots or 0) > used[d.id]]


async def check_buy_in_donation(
    session: AsyncSession, donation_id: int, *, guild_id: int, competition_id: int | None
) -> Donation:
    """The donation a Host picked to pay a buy-in: must be a buy-in donation of this
    competition (or held, without one) with a free spot."""
    donation = await session.get(Donation, donation_id)
    if (
        donation is None
        or donation.guild_id != guild_id
        or donation.competition_id != competition_id
        or not donation.kind.buys_in
    ):
        raise InvalidInputError("That donation can't pay buy-ins for this competition.")
    if await free_spots(session, donation) <= 0:
        raise InvalidInputError("All spots of that donation are already used.")
    return donation


async def delete_donation(session: AsyncSession, donation_id: int, *, guild_id: int) -> Donation:
    """Remove a donation added by mistake. Refused while buy-ins use its spots."""
    donation = await session.get(Donation, donation_id)
    if donation is None or donation.guild_id != guild_id:
        raise InvalidInputError("This donation no longer exists.")
    if donation.kind.buys_in and (await spots_used(session, [donation.id]))[donation.id]:
        raise InvalidInputError(
            "Players are bought in with this donation. Undo those buy-ins first "
            "(Undo buy-in on their cards)."
        )
    await session.delete(donation)
    await session.flush()
    return donation


@dataclass(frozen=True)
class DonationTotals:
    count: int = 0
    total_gp: int = 0
    spots: int = 0  # Buy-in spots in total.
    spots_used: int = 0


async def donation_totals(
    session: AsyncSession, *, guild_id: int, competition_id: int | None
) -> DonationTotals:
    donations = await list_donations(session, guild_id=guild_id, competition_id=competition_id)
    buy_ins = [d for d in donations if d.kind.buys_in]
    used = await spots_used(session, [d.id for d in buy_ins])
    return DonationTotals(
        count=len(donations),
        total_gp=sum(d.amount_gp for d in donations),
        spots=sum(d.spots or 0 for d in buy_ins),
        spots_used=sum(used.values()),
    )


# --- The donor's own public message (while they have no public signup message) -------


def _message_scope(guild_id: int, competition_id: int | None):
    """A competition's tracked messages, or (None) the guild's held donor messages."""
    if competition_id is None:
        return (
            CompetitionMessage.guild_id == guild_id,
            CompetitionMessage.competition_id.is_(None),
        )
    return (CompetitionMessage.competition_id == competition_id,)


async def get_donor_message(
    session: AsyncSession,
    *,
    guild_id: int,
    competition_id: int | None,
    donor_discord_user_id: int,
) -> CompetitionMessage | None:
    return await session.scalar(
        select(CompetitionMessage).where(
            *_message_scope(guild_id, competition_id),
            CompetitionMessage.kind == DONOR_MESSAGE_KIND,
            CompetitionMessage.discord_user_id == donor_discord_user_id,
        )
    )


async def set_donor_message(
    session: AsyncSession,
    *,
    guild_id: int,
    competition_id: int | None,
    donor_discord_user_id: int,
    channel_id: int | None,
    message_id: int | None,
) -> None:
    """Track (or with message_id None, forget) the donor's public donation message.
    competition_id None: a held donation's message (no competition yet)."""
    old = await get_donor_message(
        session,
        guild_id=guild_id,
        competition_id=competition_id,
        donor_discord_user_id=donor_discord_user_id,
    )
    if old is not None:
        await session.delete(old)
        await session.flush()
    if channel_id is not None and message_id is not None:
        session.add(
            CompetitionMessage(
                competition_id=competition_id,
                guild_id=guild_id,
                channel_id=channel_id,
                message_id=message_id,
                kind=DONOR_MESSAGE_KIND,
                discord_user_id=donor_discord_user_id,
            )
        )
    await session.flush()


async def donor_ids(session: AsyncSession, competition_id: int) -> list[int]:
    """Everyone who donated to a competition."""
    rows = await session.scalars(
        select(Donation.donor_discord_user_id)
        .where(Donation.competition_id == competition_id)
        .distinct()
    )
    return list(rows.all())
