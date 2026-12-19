from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from bot.domain import (
    DEFAULT_BUY_IN_GP,
    MAX_COMPETITION_NAME_LENGTH,
    CaptainPreference,
    CombatAchievementTier,
    DonationKind,
    EhbRange,
    new_public_key,
)


def _str_enum(enum_cls: type, name: str) -> Enum:
    # Stored as VARCHAR holding the enum *value* (e.g. "0-2"), not a native PG enum,
    # so adding options later only needs a code change.
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        length=16,
        values_callable=lambda e: [m.value for m in e],
    )


class Base(DeclarativeBase):
    pass


class GuildConfig(Base):
    """Per-server settings, set by a server admin with /init."""

    __tablename__ = "guild_configs"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # The Host role: can do everything with competitions.
    host_role_id: Mapped[int] = mapped_column(BigInteger)
    # Public channel for players: competition news.
    announcement_channel_id: Mapped[int] = mapped_column(BigInteger)
    # Hosts-only competition admin channel, for host panels.
    admin_channel_id: Mapped[int] = mapped_column(BigInteger)
    # Public channel with one message per signup (tracked on Signup.message_id).
    signup_channel_id: Mapped[int] = mapped_column(BigInteger)
    # Optional: given to the captains by the bot (cogs/captains.py).
    captain_role_id: Mapped[int | None] = mapped_column(BigInteger)
    updated_by_id: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class GivenCaptainRole(Base):
    """Someone who got the Captain role from the bot, so it only takes away roles it gave.
    Not linked to the competition: the role must still be taken away after that is deleted."""

    __tablename__ = "given_captain_roles"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    role_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class Competition(Base):
    __tablename__ = "competitions"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Random, created automatically; use this in public places (website URLs), never `id`.
    # It identifies the competition but is not a secret: don't use it to grant access.
    public_key: Mapped[str] = mapped_column(
        String(16), unique=True, index=True, default=new_public_key
    )
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(String(MAX_COMPETITION_NAME_LENGTH))
    # Draft is set later from the host panel; both are NULL until then.
    draft_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    signups_close_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # What one buy-in costs (GP); with donations it makes up the prize pool.
    buy_in_gp: Mapped[int] = mapped_column(BigInteger, server_default=str(DEFAULT_BUY_IN_GP))
    # The draft itself (services/draft.py); draft_at above is only when it's planned.
    draft_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # SECRET: whoever has it can run the draft on the website (/draft/<key>). Only ever shown
    # privately to Hosts. NULL until a Host first asks for the link.
    draft_key: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    created_by_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def signup_deadline(self) -> datetime:
        """Signups close before the draft once one is set; until then, at the start."""
        return self.signups_close_at or self.starts_at

    @property
    def signup_close_hours(self) -> int | None:
        if self.draft_at is None or self.signups_close_at is None:
            return None
        return int((self.draft_at - self.signups_close_at).total_seconds() // 3600)

    signups: Mapped[list["Signup"]] = relationship(
        back_populates="competition", cascade="all, delete-orphan"
    )


class Signup(Base):
    __tablename__ = "signups"
    __table_args__ = (UniqueConstraint("competition_id", "discord_user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), index=True
    )
    discord_user_id: Mapped[int] = mapped_column(BigInteger)
    osrs_username: Mapped[str] = mapped_column(String(12))
    captain: Mapped[CaptainPreference] = mapped_column(_str_enum(CaptainPreference, "captain"))
    ehb_range: Mapped[EhbRange] = mapped_column(_str_enum(EhbRange, "ehb_range"))
    # NULL for signups made before the question was added.
    ca_tier: Mapped[CombatAchievementTier | None] = mapped_column(
        _str_enum(CombatAchievementTier, "ca_tier")
    )
    # Set when a Host chose them as captain (`captain` is only their own wish). Their partner
    # is captain too, but isn't marked. They get a team when the draft starts.
    captain_chosen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # SECRET: whoever has it can pick for this captain's team on its turn (/captain/<key>).
    # Partners share one, so only one of them has it. NULL until Hosts ask for the links.
    captain_key: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    # Optional: the Discord user they'd like to be teamed with.
    partner_discord_user_id: Mapped[int | None] = mapped_column(BigInteger)
    # Set when the player drops out; the signup is kept. Signing up again clears it.
    dropped_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who dropped them out: the player themselves, or a Host.
    dropped_out_by_id: Mapped[int | None] = mapped_column(BigInteger)
    # Set by a Host when the player has paid the buy-in.
    bought_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bought_in_by_id: Mapped[int | None] = mapped_column(BigInteger)
    # Set when the buy-in was paid by a donation (a spot of a buy-in donation).
    bought_in_donation_id: Mapped[int | None] = mapped_column(
        ForeignKey("donations.id", ondelete="SET NULL"), index=True
    )
    # This signup's public message in the signup channel; edited in place on changes.
    message_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    # This signup's message in the competition admin channel (with the Hosts' Edit button).
    admin_message_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    admin_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    competition: Mapped[Competition] = relationship(back_populates="signups")


class Team(Base):
    """A team in a competition. Created when the draft starts."""

    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), index=True
    )
    # Their partner is captain too, but isn't stored here.
    captain_signup_id: Mapped[int] = mapped_column(
        ForeignKey("signups.id", ondelete="CASCADE"), unique=True
    )
    # Place in the draft order (0 first), random.
    position: Mapped[int]


class TeamMember(Base):
    """A player in a team, captains included. Created by the draft."""

    __tablename__ = "team_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    signup_id: Mapped[int] = mapped_column(
        ForeignKey("signups.id", ondelete="CASCADE"), unique=True
    )
    # 1, 2, ...; players picked in one go share one. NULL: the captains.
    pick_number: Mapped[int | None]


class CompetitionMessage(Base):
    """A message the bot posted for a competition (announcement, host panel).

    Tracked so competition messages can be found again (e.g. /dev-reset deletes them).
    Signup-channel messages are tracked on Signup.message_id instead.
    """

    __tablename__ = "competition_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    # NULL for a held donor message (no competition yet; create_competition assigns it).
    competition_id: Mapped[int | None] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), index=True
    )
    # Set for held donor messages, which have no competition to find their guild by.
    guild_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    # What it is, e.g. "announcement" or "host_panel".
    kind: Mapped[str] = mapped_column(String(32))
    # kind "donor": the donor's own public donation message (they haven't signed up).
    discord_user_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PendingBuyIn(Base):
    """A buy-in a Host recorded (/buyin) before the player signed up.

    Without a competition (none running or upcoming), competition_id is NULL and it's for
    the guild's next competition: create_competition assigns it.

    Applied to the player's signup (Signup.bought_in_*) when they sign up, then deleted.
    """

    __tablename__ = "pending_buy_ins"
    __table_args__ = (UniqueConstraint("competition_id", "discord_user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    competition_id: Mapped[int | None] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), index=True
    )
    discord_user_id: Mapped[int] = mapped_column(BigInteger)
    bought_in_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bought_in_by_id: Mapped[int] = mapped_column(BigInteger)
    # Paid by a donation spot (applied to the signup with it).
    donation_id: Mapped[int | None] = mapped_column(
        ForeignKey("donations.id", ondelete="SET NULL"), index=True
    )


class Donation(Base):
    """A donation recorded by a Host (/donation add).

    Without a competition, competition_id is NULL and it's for the guild's next
    competition (create_competition assigns it, like PendingBuyIn).
    Buy-in donations (DonationKind.buys_in) have `spots`; each Signup / PendingBuyIn with
    this donation's id uses one.
    """

    __tablename__ = "donations"

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    competition_id: Mapped[int | None] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), index=True
    )
    donor_discord_user_id: Mapped[int] = mapped_column(BigInteger)
    # Their name in the server when it was added, for the website (it can't ask Discord).
    donor_name: Mapped[str | None] = mapped_column(String(100))
    amount_gp: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[DonationKind] = mapped_column(_str_enum(DonationKind, "donation_kind"))
    # DonationKind.GOAL: what it's for, e.g. "MVP" or "Most Vorkath KC".
    goal: Mapped[str | None] = mapped_column(String(100))
    # Buy-in donations: how many players it pays for.
    spots: Mapped[int | None]
    created_by_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
