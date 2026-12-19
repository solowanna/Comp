import pytest

from bot.draft_rules import describe_sizes, turn


def _run(sizes: list[int], players: int) -> tuple[list[tuple[int, int, int]], list[int]]:
    """Play a whole draft, every team using all its picks: (round, team, picks) per turn."""
    sizes = list(sizes)
    turns = []
    while now := turn(sizes, players):
        turns.append((now.round, now.team, now.picks))
        sizes[now.team] += now.picks
    return turns, sizes


def test_snake_with_two_picks_and_three_for_a_captain_without_partner():
    # Team 1 has a single captain, the others have two.
    turns, sizes = _run([2, 1, 2], 18)
    assert turns == [(1, 0, 2), (1, 1, 3), (1, 2, 2), (2, 2, 2), (2, 1, 2), (2, 0, 2)]
    assert sizes == [6, 6, 6]


@pytest.mark.parametrize("teams", [2, 3, 5, 8])
@pytest.mark.parametrize("captains", [1, 2])
def test_everyone_gets_a_team_and_sizes_differ_by_at_most_one(teams, captains):
    for players in range(teams * 2 + 1, teams * 9):
        turns, sizes = _run([captains] * teams, players)
        assert sum(sizes) == players
        assert max(sizes) - min(sizes) <= 1, (players, sizes)
        assert all(1 <= picks <= 3 for _, _, picks in turns)


def test_a_turn_continues_until_all_picks_are_used():
    assert turn([2, 2], 12).picks == 2
    assert (turn([3, 2], 12).team, turn([3, 2], 12).picks) == (0, 1)
    assert turn([4, 2], 12).team == 1


def test_going_over_with_partners_is_made_up_for_next_turn():
    # Team 0 took partners with one pick left: 5 instead of 4.
    assert (turn([5, 4], 16).team, turn([5, 4], 16).picks) == (1, 2)
    assert (turn([5, 6], 16).team, turn([5, 6], 16).picks) == (0, 1)


def test_no_turn_when_everyone_is_in_a_team():
    assert turn([4, 4], 8) is None
    assert turn([], 0) is None


def test_describe_sizes():
    assert describe_sizes(12, 3) == "3 teams of 4"
    assert describe_sizes(13, 3) == "1 team of 5 and 2 of 4"
    assert describe_sizes(14, 3) == "2 teams of 5 and 1 of 4"
