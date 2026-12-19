"""Snake draft rules (pure; no Discord or database).

Every turn is 2 picks. A captain's partner is captain of the same team too; a captain without
one gets 3 picks in their first turn. So every team has 4 players after round 1, 6 after
round 2, and so on.
"""

from dataclasses import dataclass

PICKS_PER_TURN = 2
CAPTAINS_PER_TEAM = 2


@dataclass(frozen=True)
class Turn:
    round: int
    team: int  # Index in draft order.
    picks: int  # How many players the team can still pick this turn.


def turn(sizes: list[int], players: int) -> Turn | None:
    """Whose turn it is, from how many players each team has (in draft order, with captains).

    players: everyone who'll be in a team. None when they all are. Round 1 goes 1-2-3, round 2
    goes 3-2-1, and so on. If the players don't divide evenly, the first teams to get there in
    the last round get one extra. Only sizes matter: undoing a pick, a player dropping out or
    partners who went over the limit need no bookkeeping, the next turns make up for it.
    """
    if not sizes or sum(sizes) >= players:
        return None
    size, extra = divmod(players, len(sizes))
    if extra and sum(s > size for s in sizes) < extra:
        size += 1  # There are still extra places to give away.
    round_ = 1
    while True:
        goal = min(CAPTAINS_PER_TEAM + PICKS_PER_TURN * round_, size)
        order = range(len(sizes)) if round_ % 2 else reversed(range(len(sizes)))
        for index in order:
            if sizes[index] < goal:
                return Turn(round_, index, min(goal - sizes[index], players - sum(sizes)))
        round_ += 1


def describe_sizes(players: int, teams: int) -> str:
    """E.g. "3 teams of 4", or "1 team of 5 and 2 of 4"."""
    size, extra = divmod(players, teams)
    if not extra:
        return f"{teams} teams of {size}"
    return f"{extra} team{'s' if extra != 1 else ''} of {size + 1} and {teams - extra} of {size}"
