"""Random made-up players for the dev commands (cogs/dev.py). Pure: no Discord or database."""

import random
import zlib
from dataclasses import dataclass

from bot.domain import CaptainPreference, CombatAchievementTier, EhbRange

MAX_RANDOM_PLAYERS = 200

_FIRST = [
    "Iron",
    "Pure",
    "Dark",
    "Void",
    "Rune",
    "Dragon",
    "Lazy",
    "Salty",
    "Tiny",
    "Mad",
    "Old",
    "Holy",
    "Wild",
    "Frost",
    "Shadow",
    "Lucky",
    "Sir",
    "Lady",
    "Big",
    "Slow",
    "Fast",
    "Drunk",
    "Sneaky",
    "Gold",
    "Ruby",
]
_SECOND = [
    "Zerk",
    "Mage",
    "Ranger",
    "Goblin",
    "Cow",
    "Jad",
    "Zuk",
    "Vork",
    "Olm",
    "Hydra",
    "Bones",
    "Whip",
    "Scim",
    "Cape",
    "Duck",
    "Yew",
    "Shark",
    "Lobby",
    "Smith",
    "Miner",
    "Slayer",
    "Pker",
    "Skiller",
    "Rat",
    "Imp",
]


@dataclass
class FakePlayer:
    name: str
    captain: CaptainPreference
    ehb: EhbRange
    ca_tier: CombatAchievementTier
    bought_in: bool
    partner: str | None = None  # Name; a name that isn't in the list isn't signed up.


def fake_user_id(name: str) -> int:
    """A made-up Discord id for a test player: the same name always gets the same one. At
    most 10 digits, while real ids have 17 or more, so it can never be a real user."""
    return zlib.crc32(name.lower().encode()) + 1


def _new_name(taken: set[str]) -> str:
    """An unused, OSRS-like name of at most 12 characters."""
    while True:
        name = random.choice(_FIRST) + random.choice((" ", "_", "")) + random.choice(_SECOND)
        if random.random() < 0.4:
            name += str(random.randint(1, 99))
        if len(name) <= 12 and name.lower() not in taken:
            taken.add(name.lower())
            return name


def random_players(count: int, taken: set[str]) -> list[FakePlayer]:
    """A realistic mix: only about enough captains (5% yes and 3% maybe, at least 2 and 1),
    85% bought in, 30% in pairs who named each other, 6% who weren't named back, and 2% whose
    partner isn't signed up. `taken`: lowercase names already in use; new ones are added."""
    captains = [CaptainPreference.YES] * max(2, round(count * 0.05))
    captains += [CaptainPreference.MAYBE] * max(1, round(count * 0.03))
    captains += [CaptainPreference.NO] * count
    captains = captains[:count]
    unpaid = round(count * 0.15) or int(count > 1)
    paid = [False] * unpaid + [True] * (count - unpaid)
    random.shuffle(captains)
    random.shuffle(paid)
    players = [
        FakePlayer(
            name=_new_name(taken),
            captain=captain,
            ehb=random.choice(list(EhbRange)),
            ca_tier=random.choice(list(CombatAchievementTier)),
            bought_in=bought_in,
        )
        for captain, bought_in in zip(captains, paid, strict=True)
    ]

    free = random.sample(players, count)
    for _ in range(round(count * 0.15)):
        a, b = free.pop(), free.pop()
        a.partner, b.partner = b.name, a.name
    for _ in range(min(round(count * 0.06), len(free) - 1)):
        free.pop().partner = free[0].name  # free[0] never names anyone back.
    for _ in range(min(round(count * 0.02), len(free) - 1)):
        free.pop().partner = _new_name(taken)
    return players
