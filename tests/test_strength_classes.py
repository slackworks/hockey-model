"""Tests for the strength classes of stints and the strength totals of a game (#41)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hockey_model.game_model.strength_classes import (
    GoalMark,
    StrengthClass,
    TeamTotals,
    classify,
    game_totals,
    mirror,
    totals_problem,
)
from hockey_model.stints import Interval, Stint, build_stints

HOME = "EDM"
AWAY = "LAK"


def _stint(start: int, end: int, home: int, away: int, *, goalies: tuple = (1, 1)) -> Stint:
    return Stint(
        1,
        start,
        end,
        tuple(range(100, 100 + home)),
        tuple(range(200, 200 + away)),
        tuple(range(300, 300 + goalies[0])),
        tuple(range(400, 400 + goalies[1])),
    )


@pytest.mark.parametrize(
    ("home", "away", "goalies", "expected"),
    [
        (5, 5, (1, 1), (StrengthClass.EV5, StrengthClass.EV5)),
        (4, 4, (1, 1), (StrengthClass.EV4, StrengthClass.EV4)),
        (3, 3, (1, 1), (StrengthClass.EV3, StrengthClass.EV3)),
        (5, 4, (1, 1), (StrengthClass.PP1, StrengthClass.PK1)),
        (4, 3, (1, 1), (StrengthClass.PP1, StrengthClass.PK1)),
        (4, 5, (1, 1), (StrengthClass.PK1, StrengthClass.PP1)),
        (5, 3, (1, 1), (StrengthClass.PP2, StrengthClass.PK2)),
        (3, 5, (1, 1), (StrengthClass.PK2, StrengthClass.PP2)),
        (6, 5, (0, 1), (StrengthClass.EN_FOR, StrengthClass.EN_AGAINST)),
        (6, 4, (0, 1), (StrengthClass.EN_FOR, StrengthClass.EN_AGAINST)),
        (5, 6, (1, 0), (StrengthClass.EN_AGAINST, StrengthClass.EN_FOR)),
        (6, 6, (0, 0), (StrengthClass.OTHER, StrengthClass.OTHER)),
        (5, 5, (2, 1), (StrengthClass.OTHER, StrengthClass.OTHER)),
        (6, 5, (1, 1), (StrengthClass.OTHER, StrengthClass.OTHER)),
        (2, 5, (1, 1), (StrengthClass.OTHER, StrengthClass.OTHER)),
        (7, 5, (0, 1), (StrengthClass.OTHER, StrengthClass.OTHER)),
        (3, 5, (0, 1), (StrengthClass.EN_FOR, StrengthClass.EN_AGAINST)),
        (6, 3, (0, 1), (StrengthClass.EN_FOR, StrengthClass.EN_AGAINST)),
    ],
)
def test_classify_names_the_class_of_each_side(home, away, goalies, expected) -> None:
    assert classify(_stint(0, 10, home, away, goalies=goalies)) == expected


def test_mirror_is_its_own_inverse() -> None:
    assert all(mirror(mirror(c)) is c for c in StrengthClass)
    assert mirror(StrengthClass.PP1) is StrengthClass.PK1
    assert mirror(StrengthClass.EN_FOR) is StrengthClass.EN_AGAINST
    assert mirror(StrengthClass.EV5) is StrengthClass.EV5


def _shifts(team: str, base: int, spans: dict[int, list[tuple[int, int]]]) -> list[Interval]:
    return [
        Interval(base + player, team, 1, start, end)
        for player, found in spans.items()
        for start, end in found
    ]


def test_a_shift_that_spans_a_state_change_splits_its_time_between_the_classes() -> None:
    # Home player 0 to 4 stay on for 0-60. Away player 4 sits in the box from 20 to 50, so
    # every home shift spans two changes of strength.
    home = {p: [(0, 60)] for p in range(5)} | {9: [(0, 60)]}
    away = {p: [(0, 60)] for p in range(4)} | {4: [(0, 20), (50, 60)], 9: [(0, 60)]}
    positions = {1000 + 9: "G", 2000 + 9: "G"}
    built = build_stints(
        _shifts(HOME, 1000, home) + _shifts(AWAY, 2000, away), positions, HOME, AWAY
    )

    home_totals, away_totals = game_totals(built.stints, [GoalMark(1, 50, home=True)])

    assert home_totals.seconds == {StrengthClass.EV5: 30, StrengthClass.PP1: 30}
    assert away_totals.seconds == {StrengthClass.EV5: 30, StrengthClass.PK1: 30}
    # The goal at the second of the change belongs to the players before the change.
    assert home_totals.goals == {StrengthClass.PP1: 1}
    assert away_totals.goals == {}


def test_a_penalty_shot_goal_counts_in_the_other_class() -> None:
    stints = [_stint(0, 60, 5, 5)]

    home, away = game_totals(stints, [GoalMark(1, 30, home=False, penalty_shot=True)])

    assert away.goals == {StrengthClass.OTHER: 1}
    assert home.goals == {}


def test_a_goal_that_no_stint_owns_raises() -> None:
    with pytest.raises(ValueError, match="period 2 second 30"):
        game_totals([_stint(0, 60, 5, 5)], [GoalMark(2, 30, home=True)])


def test_totals_reconcile_when_the_goals_match_the_score() -> None:
    stints = [_stint(0, 60, 5, 4), _stint(60, 90, 5, 5)]
    home, away = game_totals(stints, [GoalMark(1, 30, home=True)])

    assert totals_problem(home, away, (1, 0), 90) is None
    assert "home goals" in str(totals_problem(home, away, (2, 0), 90))
    assert "away goals" in str(totals_problem(home, away, (1, 3), 90))


def test_totals_with_no_time_do_not_reconcile() -> None:
    home, away = game_totals([], [])

    assert totals_problem(home, away, (0, 0), 3600) == "the stints hold no time"


@pytest.mark.parametrize(("length", "reconciles"), [(3600, True), (3605, True), (3606, False)])
def test_totals_must_hold_the_playing_time_of_the_game(length: int, reconciles: bool) -> None:
    home, away = game_totals([_stint(0, 3600, 5, 5)], [])

    assert (totals_problem(home, away, (0, 0), length) is None) is reconciles


@given(st.integers(0, 7), st.integers(0, 7), st.integers(0, 2), st.integers(0, 2))
def test_a_swap_of_the_sides_swaps_the_classes(home, away, home_goalies, away_goalies) -> None:
    here = _stint(0, 1, home, away, goalies=(home_goalies, away_goalies))
    there = _stint(0, 1, away, home, goalies=(away_goalies, home_goalies))

    assert classify(there) == classify(here)[::-1]


@given(
    st.integers(0, 200), st.integers(0, 4), st.integers(0, 4), st.integers(0, 4), st.integers(0, 4)
)
def test_totals_reconcile_exactly_when_the_time_and_goals_match(
    seconds, home_goals, away_goals, home_final, away_final
) -> None:
    home = TeamTotals({StrengthClass.EV5: seconds}, {StrengthClass.EV5: home_goals})
    away = TeamTotals({StrengthClass.EV5: seconds}, {StrengthClass.EV5: away_goals})

    problem = totals_problem(home, away, (home_final, away_final), seconds)

    matches = seconds > 0 and (home_goals, away_goals) == (home_final, away_final)
    assert (problem is None) is matches


@given(
    st.lists(
        st.tuples(
            st.integers(1, 90),
            st.integers(2, 6),
            st.integers(2, 6),
            st.integers(0, 1),
            st.integers(0, 1),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_team_time_is_conserved_and_the_sides_mirror(rows) -> None:
    stints, start = [], 0
    for length, home, away, home_goalie, away_goalie in rows:
        stints.append(_stint(start, start + length, home, away, goalies=(home_goalie, away_goalie)))
        start += length

    home, away = game_totals(stints, [])

    assert sum(home.seconds.values()) == sum(away.seconds.values()) == start
    assert {mirror(c): s for c, s in home.seconds.items()} == dict(away.seconds)


def test_an_away_goal_takes_the_class_of_the_away_side() -> None:
    _, away = game_totals([_stint(0, 60, 5, 4)], [GoalMark(1, 30, home=False)])

    assert away.goals == {StrengthClass.PK1: 1}


def test_class_seconds_that_do_not_mirror_do_not_reconcile() -> None:
    home = TeamTotals({StrengthClass.PP1: 60}, {})
    away = TeamTotals({StrengthClass.EV5: 60}, {})

    problem = totals_problem(home, away, (0, 0), 60)

    assert problem == "the class seconds of the two teams do not mirror"


def test_two_goals_of_one_class_both_count() -> None:
    stints = [_stint(0, 60, 5, 5)]

    home, away = game_totals(stints, [GoalMark(1, 10, home=True), GoalMark(1, 40, home=True)])

    assert home.goals == {StrengthClass.EV5: 2}
    assert away.goals == {}
