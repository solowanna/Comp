"""Pure domain types and helpers (no Discord or database dependencies)."""

import re
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum

# No 0/o, 1/l/i: easy to read out and type over.
PUBLIC_KEY_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
PUBLIC_KEY_LENGTH = 8


def new_public_key() -> str:
    """Random key to identify something publicly (e.g. in a website URL). Not a secret."""
    return "".join(secrets.choice(PUBLIC_KEY_ALPHABET) for _ in range(PUBLIC_KEY_LENGTH))


DRAFT_KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def new_draft_key() -> str:
    """Secret key for the page that runs the draft (256 random bits)."""
    return secrets.token_urlsafe(32)


class CaptainPreference(StrEnum):
    YES = "yes"
    NO = "no"
    MAYBE = "maybe"


class EhbRange(StrEnum):
    """Self-reported EHB guess chosen at signup. Stored exactly as picked."""

    R0_2 = "0-2"
    R2_4 = "2-4"
    R4_6 = "4-6"
    R6_8 = "6-8"
    R8_10 = "8-10"
    R10_PLUS = "10+"


class CombatAchievementTier(StrEnum):
    """Highest Combat Achievement tier the player has completed, chosen at signup."""

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"
    ELITE = "elite"
    MASTER = "master"
    GRANDMASTER = "grandmaster"

    @property
    def label(self) -> str:
        return self.value.capitalize()


# OSRS display names: 1-12 chars of letters, digits, spaces, hyphens, underscores.
_OSRS_NAME_RE = re.compile(r"^[A-Za-z0-9 _-]{1,12}$")

DATETIME_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d")
DATETIME_HINT = "YYYY-MM-DD HH:MM (UTC)"
DEFAULT_SIGNUP_CLOSE_HOURS = 3
MAX_COMPETITION_NAME_LENGTH = 50
MAX_SIGNUP_CLOSE_HOURS = 168


class InvalidInputError(ValueError):
    """User-supplied input failed validation; message is safe to show to the user."""


class PartnerTakenError(InvalidInputError):
    """The chosen partner already has another partner."""


def normalize_osrs_username(raw: str) -> str:
    name = " ".join(raw.split())
    if not _OSRS_NAME_RE.fullmatch(name):
        raise InvalidInputError(
            "OSRS usernames are 1-12 characters: letters, numbers, spaces, - and _."
        )
    return name


def normalize_competition_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not 1 <= len(name) <= MAX_COMPETITION_NAME_LENGTH:
        raise InvalidInputError(
            f"The competition name must be 1 to {MAX_COMPETITION_NAME_LENGTH} characters."
        )
    return name


def parse_utc_datetime(raw: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD' (midnight) as a UTC datetime."""
    text = raw.strip()
    for fmt in DATETIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise InvalidInputError(f"Could not read `{raw}` as a date. Use {DATETIME_HINT}.")


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def validate_period(
    *,
    starts_at: datetime,
    ends_at: datetime,
    draft_at: datetime | None = None,
) -> None:
    """Validate a competition's start/end (and an already-set draft against the start)."""
    if ends_at <= starts_at:
        raise InvalidInputError("The end date must be after the start date.")
    if draft_at is not None and draft_at >= starts_at:
        raise InvalidInputError(
            f"The draft ({_fmt(draft_at)}) must stay before the start date. Change the draft first."
        )


def parse_close_hours(raw: str) -> int:
    text = raw.strip()
    if not text.isdigit() or not 0 <= int(text) <= MAX_SIGNUP_CLOSE_HOURS:
        raise InvalidInputError(
            f"Hours before the draft must be a whole number from 0 to {MAX_SIGNUP_CLOSE_HOURS}."
        )
    return int(text)


def compute_signups_close(
    *,
    draft_at: datetime,
    signup_close_hours: int,
    starts_at: datetime,
    now: datetime,
) -> datetime:
    """Validate a draft time and return when signups close (signups close -> draft -> start)."""
    if draft_at >= starts_at:
        raise InvalidInputError("The draft must be before the start date.")
    if not 0 <= signup_close_hours <= MAX_SIGNUP_CLOSE_HOURS:
        raise InvalidInputError(
            f"Hours before the draft must be between 0 and {MAX_SIGNUP_CLOSE_HOURS}."
        )
    signups_close_at = draft_at - timedelta(hours=signup_close_hours)
    if signups_close_at <= now:
        raise InvalidInputError(
            f"Signups would close at {_fmt(signups_close_at)}, which is already in the past."
        )
    return signups_close_at


# --- Donations ---------------------------------------------------------------


class DonationKind(StrEnum):
    """What a Host-recorded donation is for."""

    GOAL = "goal"  # A prize for a goal the Host describes (MVP, most KC at a boss, ...).
    PRIZE_POOL = "prize_pool"  # Added to the general prize pool.
    BUY_INS = "buy_ins"  # Buys in X players; Hosts pick who gets each spot.
    CAPTAINS = "captains"  # Buys in the captains (chosen by the Hosts); Hosts assign spots.

    @property
    def label(self) -> str:
        return {
            DonationKind.GOAL: "Prize for a goal",
            DonationKind.PRIZE_POOL: "Prize pool",
            DonationKind.BUY_INS: "Buy-ins for players",
            DonationKind.CAPTAINS: "Buy-ins for captains",
        }[self]

    @property
    def buys_in(self) -> bool:
        """Whether the donation pays buy-ins (has spots Hosts assign to players)."""
        return self in (DonationKind.BUY_INS, DonationKind.CAPTAINS)


DEFAULT_BUY_IN_GP = 5_000_000  # A competition's buy-in unless the Host sets another.
MAX_DONATION_GP = 1_000_000_000_000  # 1T: far above any real donation; guards typos.
MAX_DONATION_SPOTS = 100
_GP_SUFFIXES = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def parse_gp(raw: str) -> int:
    """Parse an OSRS GP amount: "50m", "1.5b", "500k", "250000" or "1,000,000"."""
    text = raw.strip().lower().replace(",", "").replace(" ", "").removesuffix("gp")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb]?)", text)
    if not match:
        raise InvalidInputError(
            f"`{raw.strip()}` isn't an amount. Use e.g. `50m`, `500k`, `1.5b` or `250000`."
        )
    amount = round(float(match[1]) * _GP_SUFFIXES[match[2]])
    if amount <= 0:
        raise InvalidInputError("The amount must be more than 0 GP.")
    if amount > MAX_DONATION_GP:
        raise InvalidInputError("That amount is too large.")
    return amount


def format_gp(amount: int) -> str:
    """Short GP amount, e.g. 50_000_000 -> "50M GP", 1_500_000 -> "1.5M GP"."""
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if amount >= size:
            number = f"{amount / size:.2f}".rstrip("0").rstrip(".")
            return f"{number}{suffix} GP"
    return f"{amount} GP"


def parse_spots(raw: str) -> int:
    """Number of players a buy-in donation pays for."""
    text = raw.strip()
    if not text.isdigit() or not 1 <= int(text) <= MAX_DONATION_SPOTS:
        raise InvalidInputError(
            f"Number of people must be a whole number from 1 to {MAX_DONATION_SPOTS}."
        )
    return int(text)


def gp_input(amount: int) -> str:
    """An amount as Hosts type it in forms, e.g. 5_000_000 -> "5m" (parse_gp reads it back)."""
    return format_gp(amount).removesuffix(" GP").lower()
