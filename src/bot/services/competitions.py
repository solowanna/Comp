"""Competition and signup business logic. Takes an AsyncSession; caller commits."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Competition, CompetitionMessage, Donation, PendingBuyIn, Signup
from bot.domain import (
    DEFAULT_BUY_IN_GP,
    CaptainPreference,
    CombatAchievementTier,
    EhbRange,
    InvalidInputError,
    PartnerTakenError,
    compute_signups_close,
    normalize_competition_name,
    validate_period,
)
from bot.services.donations import DonationTotals, check_buy_in_donation, donation_totals


async def _ensure_no_overlap(
    session: AsyncSession,
    *,
    guild_id: int,
    starts_at: datetime,
    ends_at: datetime,
    exclude_id: int | None = None,
) -> None:
    query = select(Competition).where(
        Competition.guild_id == guild_id,
        Competition.starts_at < ends_at,
        Competition.ends_at > starts_at,
    )
    if exclude_id is not None:
        query = query.where(Competition.id != exclude_id)
    overlapping = await session.scalar(query)
    if overlapping is not None:
        start, end = (int(dt.timestamp()) for dt in (overlapping.starts_at, overlapping.ends_at))
        raise InvalidInputError(
            f"These dates overlap with another competition (<t:{start}:f> to <t:{end}:f>)."
        )


async def create_competition(
    session: AsyncSession,
    *,
    guild_id: int,
    name: str,
    starts_at: datetime,
    ends_at: datetime,
    created_by_id: int,
    now: datetime,
    buy_in_gp: int = DEFAULT_BUY_IN_GP,
) -> Competition:
    name = normalize_competition_name(name)
    validate_period(starts_at=starts_at, ends_at=ends_at)
    if starts_at <= now:
        raise InvalidInputError("The start date is already in the past.")
    # Only one competition at a time: a new one can be created once the last has ended.
    active = await get_current_competition(session, guild_id=guild_id, now=now)
    if active is not None:
        start, end = (int(dt.timestamp()) for dt in (active.starts_at, active.ends_at))
        raise InvalidInputError(
            "There's already a competition that hasn't ended yet "
            f"(<t:{start}:f> to <t:{end}:f>). Only one can be active at a time: wait until it "
            "ends, or delete it from its host panel."
        )
    await _ensure_no_overlap(session, guild_id=guild_id, starts_at=starts_at, ends_at=ends_at)

    competition = Competition(
        guild_id=guild_id,
        name=name,
        starts_at=starts_at,
        ends_at=ends_at,
        buy_in_gp=buy_in_gp,
        created_by_id=created_by_id,
    )
    session.add(competition)
    await session.flush()
    # Buy-ins recorded while there was no competition (/buyin) are for this one.
    await session.execute(
        update(PendingBuyIn)
        .where(PendingBuyIn.guild_id == guild_id, PendingBuyIn.competition_id.is_(None))
        .values(competition_id=competition.id)
    )
    # Same for donations made while there was no competition, and their public messages.
    await session.execute(
        update(Donation)
        .where(Donation.guild_id == guild_id, Donation.competition_id.is_(None))
        .values(competition_id=competition.id)
    )
    await session.execute(
        update(CompetitionMessage)
        .where(CompetitionMessage.guild_id == guild_id, CompetitionMessage.competition_id.is_(None))
        .values(competition_id=competition.id)
    )
    return competition


async def get_competition(session: AsyncSession, competition_id: int) -> Competition | None:
    return await session.get(Competition, competition_id)


async def get_competition_by_key(
    session: AsyncSession, *, guild_id: int, public_key: str
) -> Competition | None:
    return await session.scalar(
        select(Competition).where(
            Competition.guild_id == guild_id, Competition.public_key == public_key
        )
    )


async def list_competitions(session: AsyncSession, *, guild_id: int) -> list[Competition]:
    """All of the guild's competitions, newest first."""
    rows = await session.scalars(
        select(Competition)
        .where(Competition.guild_id == guild_id)
        .order_by(Competition.starts_at.desc())
    )
    return list(rows.all())


async def all_signups(session: AsyncSession, competition_id: int) -> list[Signup]:
    """Every signup, also dropped out ones, in signup order."""
    rows = await session.scalars(
        select(Signup)
        .where(Signup.competition_id == competition_id)
        .order_by(Signup.created_at, Signup.id)
    )
    return list(rows.all())


async def active_signups(session: AsyncSession, competition_id: int) -> list[Signup]:
    """Everyone signed up and not dropped out, in signup order."""
    rows = await session.scalars(
        select(Signup)
        .where(Signup.competition_id == competition_id, Signup.dropped_out_at.is_(None))
        .order_by(Signup.created_at, Signup.id)
    )
    return list(rows.all())


async def update_competition(
    session: AsyncSession,
    competition: Competition,
    *,
    name: str,
    starts_at: datetime,
    ends_at: datetime,
    buy_in_gp: int | None = None,
) -> None:
    name = normalize_competition_name(name)
    validate_period(starts_at=starts_at, ends_at=ends_at, draft_at=competition.draft_at)
    await _ensure_no_overlap(
        session,
        guild_id=competition.guild_id,
        starts_at=starts_at,
        ends_at=ends_at,
        exclude_id=competition.id,
    )
    competition.name = name
    competition.starts_at = starts_at
    competition.ends_at = ends_at
    if buy_in_gp is not None:
        competition.buy_in_gp = buy_in_gp
    await session.flush()


async def set_draft(
    session: AsyncSession,
    competition: Competition,
    *,
    draft_at: datetime,
    signup_close_hours: int,
    now: datetime,
) -> None:
    competition.signups_close_at = compute_signups_close(
        draft_at=draft_at,
        signup_close_hours=signup_close_hours,
        starts_at=competition.starts_at,
        now=now,
    )
    competition.draft_at = draft_at
    await session.flush()


async def get_signup_competition(
    session: AsyncSession, *, guild_id: int, now: datetime
) -> Competition | None:
    """The competition currently accepting signups: the earliest one whose signups are open."""
    deadline = func.coalesce(Competition.signups_close_at, Competition.starts_at)
    return await session.scalar(
        select(Competition)
        .where(Competition.guild_id == guild_id, deadline > now)
        .order_by(Competition.starts_at)
        .limit(1)
    )


async def get_signup(
    session: AsyncSession, *, competition_id: int, discord_user_id: int
) -> Signup | None:
    return await session.scalar(
        select(Signup).where(
            Signup.competition_id == competition_id,
            Signup.discord_user_id == discord_user_id,
        )
    )


def has_other_partner(partner: Signup | None, discord_user_id: int) -> bool:
    """Whether a chosen partner's own signup names someone else. Not signed up, dropped out or
    no partner yet is fine."""
    return (
        partner is not None
        and partner.dropped_out_at is None
        and partner.partner_discord_user_id not in (None, discord_user_id)
    )


async def upsert_signup(
    session: AsyncSession,
    *,
    competition_id: int,
    discord_user_id: int,
    osrs_username: str,
    captain: CaptainPreference,
    ehb_range: EhbRange,
    ca_tier: CombatAchievementTier,
    partner_discord_user_id: int | None,
    now: datetime,
    enforce_deadline: bool = True,
) -> tuple[Competition, Signup, bool]:
    """Create or update a user's signup. Returns (competition, signup, created).

    The competition is re-read so deadline changes made while the modal was open apply.
    Hosts editing someone's signup pass enforce_deadline=False (they may fix signups late).
    Raises PartnerTakenError for a newly chosen partner who already has another one; an
    unchanged partner is kept, so the other answers can still be edited.
    """
    if partner_discord_user_id == discord_user_id:
        raise InvalidInputError("You can't pick yourself as your partner.")
    competition = await get_competition(session, competition_id)
    if competition is None:
        raise InvalidInputError("This competition no longer exists.")
    if enforce_deadline and now >= competition.signup_deadline:
        raise InvalidInputError("Signups for this competition are closed.")

    signup = await get_signup(
        session, competition_id=competition.id, discord_user_id=discord_user_id
    )
    if partner_discord_user_id is not None and (
        signup is None or signup.partner_discord_user_id != partner_discord_user_id
    ):
        partner = await get_signup(
            session, competition_id=competition.id, discord_user_id=partner_discord_user_id
        )
        if has_other_partner(partner, discord_user_id):
            raise PartnerTakenError(f"{partner.osrs_username} already has another partner.")
    created = signup is None
    if signup is None:
        # A Host may have recorded the buy-in before they signed up (/buyin): apply it.
        # (Looked up before adding the new signup, which isn't complete yet.)
        pending = await session.scalar(
            select(PendingBuyIn).where(
                PendingBuyIn.competition_id == competition.id,
                PendingBuyIn.discord_user_id == discord_user_id,
            )
        )
        signup = Signup(competition_id=competition.id, discord_user_id=discord_user_id)
        session.add(signup)
        if pending is not None:
            signup.bought_in_at = pending.bought_in_at
            signup.bought_in_by_id = pending.bought_in_by_id
            signup.bought_in_donation_id = pending.donation_id
            await session.delete(pending)
    signup.osrs_username = osrs_username
    signup.captain = captain
    signup.ehb_range = ehb_range
    signup.ca_tier = ca_tier
    signup.partner_discord_user_id = partner_discord_user_id
    signup.dropped_out_at = None  # Signing up again after dropping out rejoins.
    signup.dropped_out_by_id = None
    await session.flush()
    return competition, signup, created


async def remove_partner(
    session: AsyncSession, signup_id: int, *, now: datetime, enforce_deadline: bool = True
) -> tuple[Competition, Signup]:
    """Clear a signup's partner. Like editing: Hosts pass enforce_deadline=False."""
    signup = await get_signup_by_id(session, signup_id)
    competition = await get_competition(session, signup.competition_id) if signup else None
    if signup is None or competition is None or signup.dropped_out_at is not None:
        raise InvalidInputError("This signup can't be changed anymore.")
    if enforce_deadline and now >= competition.signup_deadline:
        raise InvalidInputError("Signups for this competition are closed.")
    signup.partner_discord_user_id = None
    await session.flush()
    return competition, signup


async def get_signup_by_id(session: AsyncSession, signup_id: int) -> Signup | None:
    return await session.get(Signup, signup_id)


async def set_signup_message(
    session: AsyncSession,
    signup_id: int,
    *,
    channel_id: int | None,
    message_id: int | None,
    admin: bool,
) -> None:
    """Remember a signup's message (public signup channel, or admin channel if admin=True),
    so later changes edit it in place. None forgets it (e.g. deleted after a drop-out).
    """
    signup = await session.get(Signup, signup_id)
    if signup is None:
        return
    if admin:
        signup.admin_message_channel_id = channel_id
        signup.admin_message_id = message_id
    else:
        signup.message_channel_id = channel_id
        signup.message_id = message_id
    await session.flush()


async def delete_all_competitions(session: AsyncSession, guild_id: int) -> tuple[int, int]:
    """Dev only: delete every competition in a guild (signups cascade).

    Returns (competitions deleted, signups deleted).
    """
    competition_ids = select(Competition.id).where(Competition.guild_id == guild_id)
    signups = await session.scalar(
        select(func.count()).select_from(Signup).where(Signup.competition_id.in_(competition_ids))
    )
    result = await session.execute(delete(Competition).where(Competition.guild_id == guild_id))
    # Also buy-ins held for the next competition (not tied to one, so they don't cascade).
    await session.execute(delete(PendingBuyIn).where(PendingBuyIn.guild_id == guild_id))
    await session.execute(delete(Donation).where(Donation.guild_id == guild_id))
    await session.execute(
        delete(CompetitionMessage).where(
            CompetitionMessage.guild_id == guild_id, CompetitionMessage.competition_id.is_(None)
        )
    )
    await session.flush()
    return result.rowcount, signups or 0


async def track_message(
    session: AsyncSession, *, competition_id: int, channel_id: int, message_id: int, kind: str
) -> None:
    """Remember a message posted for a competition (announcement, host panel)."""
    session.add(
        CompetitionMessage(
            competition_id=competition_id, channel_id=channel_id, message_id=message_id, kind=kind
        )
    )
    await session.flush()


async def tracked_messages(
    session: AsyncSession, competition_id: int, kind: str
) -> list[CompetitionMessage]:
    """A competition's tracked messages of one kind, oldest first."""
    rows = await session.scalars(
        select(CompetitionMessage)
        .where(CompetitionMessage.competition_id == competition_id, CompetitionMessage.kind == kind)
        .order_by(CompetitionMessage.id)
    )
    return list(rows.all())


async def forget_messages(session: AsyncSession, ids: list[int]) -> None:
    """Stop tracking messages that were deleted from Discord."""
    await session.execute(delete(CompetitionMessage).where(CompetitionMessage.id.in_(ids)))


async def competition_messages(
    session: AsyncSession, *, guild_id: int, competition_id: int | None = None
) -> list[tuple[int, int]]:
    """(channel_id, message_id) of tracked competition messages: one competition's, or
    (competition_id=None) every competition's in the guild.

    Includes announcements, host panels, donor messages and signup messages (public and
    admin channel). For the whole guild, also held donor messages (no competition yet).
    """
    in_guild = select(Competition.id).where(Competition.guild_id == guild_id)
    if competition_id is not None:
        in_guild = in_guild.where(Competition.id == competition_id)
    held = CompetitionMessage.guild_id == guild_id
    posted = await session.execute(
        select(CompetitionMessage.channel_id, CompetitionMessage.message_id).where(
            CompetitionMessage.competition_id.in_(in_guild)
            if competition_id is not None
            else (CompetitionMessage.competition_id.in_(in_guild) | held)
        )
    )
    public = await session.execute(
        select(Signup.message_channel_id, Signup.message_id).where(
            Signup.competition_id.in_(in_guild), Signup.message_id.is_not(None)
        )
    )
    admin = await session.execute(
        select(Signup.admin_message_channel_id, Signup.admin_message_id).where(
            Signup.competition_id.in_(in_guild), Signup.admin_message_id.is_not(None)
        )
    )
    return [(c, m) for c, m in [*posted.all(), *public.all(), *admin.all()]]


async def delete_competition(session: AsyncSession, competition: Competition) -> int:
    """Delete one competition (its signups and tracked messages cascade).

    Returns the number of signups deleted.
    """
    signups = await session.scalar(
        select(func.count()).select_from(Signup).where(Signup.competition_id == competition.id)
    )
    await session.execute(delete(Competition).where(Competition.id == competition.id))
    await session.flush()
    return signups or 0


async def drop_out(
    session: AsyncSession,
    *,
    competition_id: int,
    discord_user_id: int,
    now: datetime,
    by_id: int,
    as_host: bool = False,
) -> tuple[Competition, Signup]:
    """Mark a player's signup as dropped out (kept in the database).

    Players (by_id == discord_user_id) may do this until the competition ends; Hosts
    (as_host=True) any time. Signing up again (upsert_signup) clears it.
    """
    competition = await get_competition(session, competition_id)
    if competition is None:
        raise InvalidInputError("This competition no longer exists.")
    if not as_host and now >= competition.ends_at:
        raise InvalidInputError("This competition has already ended.")
    signup = await get_signup(
        session, competition_id=competition_id, discord_user_id=discord_user_id
    )
    who = "This player is" if as_host else "You're"
    if signup is None:
        raise InvalidInputError(f"{who} not signed up for this competition.")
    if signup.dropped_out_at is not None:
        raise InvalidInputError(f"{who} already dropped out of this competition.")
    signup.dropped_out_at = now
    signup.dropped_out_by_id = by_id
    await session.flush()
    return competition, signup


async def undo_drop_out(session: AsyncSession, signup_id: int) -> tuple[Competition, Signup]:
    """Make a dropped-out signup active again: a Host (any time), or the player via Sign up
    while signups are open (the caller checks that).
    """
    signup = await get_signup_by_id(session, signup_id)
    competition = await get_competition(session, signup.competition_id) if signup else None
    if signup is None or competition is None:
        raise InvalidInputError("This signup no longer exists.")
    if signup.dropped_out_at is None:
        raise InvalidInputError("This player isn't dropped out.")
    signup.dropped_out_at = None
    signup.dropped_out_by_id = None
    await session.flush()
    return competition, signup


@dataclass(frozen=True)
class SignupCounts:
    active: int  # Signed up and not dropped out.
    bought_in: int  # Of the active ones.
    dropped: int
    pending_buy_ins: int = 0  # /buyin before signing up (not in `bought_in` yet).
    donations: DonationTotals = DonationTotals()
    # Buy-ins paid by the players themselves (signed up or pending; donation-paid ones are
    # already in the donations) times the buy-in, plus all donations.
    prize_pool_gp: int = 0


async def signup_counts(session: AsyncSession, competition_id: int) -> SignupCounts:
    """How many signups a competition has: active (and how many of those bought in), dropped,
    plus buy-ins recorded for players who haven't signed up yet."""
    active = Signup.dropped_out_at.is_(None)
    row = (
        await session.execute(
            select(
                func.count().filter(active),
                func.count().filter(active, Signup.bought_in_at.is_not(None)),
                func.count().filter(Signup.dropped_out_at.is_not(None)),
            ).where(Signup.competition_id == competition_id)
        )
    ).one()
    pending = await session.scalar(
        select(func.count())
        .select_from(PendingBuyIn)
        .where(PendingBuyIn.competition_id == competition_id)
    )
    competition = await get_competition(session, competition_id)
    donations = (
        await donation_totals(session, guild_id=competition.guild_id, competition_id=competition_id)
        if competition
        else DonationTotals()
    )
    self_paid = await self_paid_buy_ins(session, competition_id)
    buy_in_gp = competition.buy_in_gp if competition else 0
    return SignupCounts(
        active=row[0],
        bought_in=row[1],
        dropped=row[2],
        pending_buy_ins=pending or 0,
        donations=donations,
        prize_pool_gp=self_paid * buy_in_gp + donations.total_gp,
    )


async def self_paid_buy_ins(session: AsyncSession, competition_id: int) -> int:
    """Buy-ins the players paid themselves: active bought-in signups and pending buy-ins,
    not paid by a donation (that money is already in the donation)."""
    signups = await session.scalar(
        select(func.count()).where(
            Signup.competition_id == competition_id,
            Signup.dropped_out_at.is_(None),
            Signup.bought_in_at.is_not(None),
            Signup.bought_in_donation_id.is_(None),
        )
    )
    pending = await session.scalar(
        select(func.count()).where(
            PendingBuyIn.competition_id == competition_id,
            PendingBuyIn.donation_id.is_(None),
        )
    )
    return (signups or 0) + (pending or 0)


async def host_panel_messages(session: AsyncSession, competition_id: int) -> list[tuple[int, int]]:
    """(channel_id, message_id) of the competition's host panel message(s)."""
    rows = await session.execute(
        select(CompetitionMessage.channel_id, CompetitionMessage.message_id).where(
            CompetitionMessage.competition_id == competition_id,
            CompetitionMessage.kind == "host_panel",
        )
    )
    return [(c, m) for c, m in rows.all()]


async def set_buy_in(
    session: AsyncSession,
    signup_id: int,
    *,
    bought_in: bool,
    by_id: int,
    now: datetime,
    donation_id: int | None = None,
) -> tuple[Competition, Signup]:
    """Host action: mark a signup as bought in (or undo it).

    donation_id: paid by that buy-in donation (uses one of its spots). Undoing frees it.
    """
    signup = await get_signup_by_id(session, signup_id)
    competition = await get_competition(session, signup.competition_id) if signup else None
    if signup is None or competition is None:
        raise InvalidInputError("This signup no longer exists.")
    if bought_in and signup.bought_in_at is not None:
        raise InvalidInputError("This player is already marked as bought in.")
    if not bought_in and signup.bought_in_at is None:
        raise InvalidInputError("This player isn't marked as bought in.")
    if bought_in and donation_id is not None:
        await check_buy_in_donation(
            session, donation_id, guild_id=competition.guild_id, competition_id=competition.id
        )
    signup.bought_in_at = now if bought_in else None
    signup.bought_in_by_id = by_id if bought_in else None
    signup.bought_in_donation_id = donation_id if bought_in else None
    await session.flush()
    return competition, signup


async def get_current_competition(
    session: AsyncSession, *, guild_id: int, now: datetime
) -> Competition | None:
    """The competition that's running or coming up next: the earliest one not yet ended."""
    return await session.scalar(
        select(Competition)
        .where(Competition.guild_id == guild_id, Competition.ends_at > now)
        .order_by(Competition.starts_at)
        .limit(1)
    )


async def add_pending_buy_in(
    session: AsyncSession,
    *,
    guild_id: int,
    competition_id: int | None,
    discord_user_id: int,
    by_id: int,
    now: datetime,
    donation_id: int | None = None,
) -> PendingBuyIn:
    """Host action: record a buy-in for a player who hasn't signed up yet.

    It's applied to their signup when they sign up (see upsert_signup). competition_id
    None (no competition yet): it's for the next one, assigned by create_competition.
    donation_id: paid by that buy-in donation (uses one of its spots).
    """
    same_competition = (
        PendingBuyIn.competition_id == competition_id
        if competition_id is not None
        else PendingBuyIn.competition_id.is_(None)
    )
    pending = await session.scalar(
        select(PendingBuyIn).where(
            PendingBuyIn.guild_id == guild_id,
            same_competition,
            PendingBuyIn.discord_user_id == discord_user_id,
        )
    )
    if pending is not None:
        raise InvalidInputError(
            "This player is already marked as bought in; it's applied when they sign up."
        )
    if donation_id is not None:
        await check_buy_in_donation(
            session, donation_id, guild_id=guild_id, competition_id=competition_id
        )
    pending = PendingBuyIn(
        guild_id=guild_id,
        competition_id=competition_id,
        discord_user_id=discord_user_id,
        bought_in_at=now,
        bought_in_by_id=by_id,
        donation_id=donation_id,
    )
    session.add(pending)
    await session.flush()
    return pending


async def pending_buy_ins(
    session: AsyncSession, competition_id: int | None, *, guild_id: int | None = None
) -> list[PendingBuyIn]:
    """Buy-ins recorded for players who haven't signed up yet, oldest first.

    competition_id None: the guild's held ones (no competition yet); guild_id is required then.
    """
    if competition_id is not None:
        scope = PendingBuyIn.competition_id == competition_id
    elif guild_id is not None:
        scope = PendingBuyIn.competition_id.is_(None) & (PendingBuyIn.guild_id == guild_id)
    else:
        raise ValueError("guild_id is required for held pending buy-ins")
    rows = await session.scalars(
        select(PendingBuyIn).where(scope).order_by(PendingBuyIn.bought_in_at)
    )
    return list(rows.all())


async def remove_pending_buy_in(
    session: AsyncSession, pending_id: int, *, guild_id: int
) -> PendingBuyIn:
    """Host action: remove a pending buy-in recorded by mistake (frees its donation spot)."""
    pending = await session.get(PendingBuyIn, pending_id)
    if pending is None or pending.guild_id != guild_id:
        raise InvalidInputError(
            "That pending buy-in no longer exists: the player may have signed up already "
            "(undo it on their signup card instead)."
        )
    await session.delete(pending)
    await session.flush()
    return pending
