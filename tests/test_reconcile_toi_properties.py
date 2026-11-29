"""Property tests for the reconciliation checks 3 and 4 of #35.

The examples in ``test_reconcile_toi.py`` pin the case of each rule. These tests pin the rule
over a generated input, so a sign error or a lost second shows even when the examples miss it.
"""

from hypothesis import given
from hypothesis import strategies as st

from hockey_model.reconcile import MAX_LISTED
from hockey_model.reconcile_toi import (
    EVEN_STRENGTH,
    POWER_PLAY,
    SHIFT_COUNT_TOLERANCE,
    SHORT_HANDED,
    EspnStrength,
    SkaterToi,
    StintStrength,
    check_shift_toi,
    check_strength_toi,
    merged_shift_counts,
    stint_strengths,
    strength_of,
)
from hockey_model.stints import Interval, Stint

HOME = "EDM"
AWAY = "LAK"

seconds = st.integers(min_value=0, max_value=4000)
players = st.integers(min_value=1, max_value=6)


@given(st.lists(st.tuples(players, seconds, seconds), max_size=20), st.integers(0, 30))
def test_the_shift_check_passes_iff_every_line_is_within_the_tolerance(
    lines: list[tuple[int, int, int]], tolerance: int
) -> None:
    result = check_shift_toi([SkaterToi(*line) for line in lines], tolerance_s=tolerance)
    over = [line for line in lines if abs(line[1] - line[2]) > tolerance]
    assert result.passed is (bool(lines) and not over)
    if over:
        assert result.detail["total"] == len(over)


@given(st.lists(players, min_size=MAX_LISTED + 1, max_size=30))
def test_only_the_first_differences_are_listed_and_the_total_counts_all(
    found: list[int],
) -> None:
    """Every line differs by 100 seconds, so every line is a difference."""
    result = check_shift_toi([SkaterToi(player, 100, 0) for player in found], tolerance_s=0)
    listed = result.detail["skaters"]
    assert result.detail["total"] == len(found)
    assert isinstance(listed, list)
    assert len(listed) == MAX_LISTED


@given(
    st.lists(players, max_size=6),
    st.lists(players, max_size=6),
    st.booleans(),
    st.booleans(),
    st.integers(0, 1200),
    st.integers(0, 1200),
)
def test_the_strength_of_a_stint_swaps_with_the_teams_and_never_leans_both_ways(
    home: list[int],
    away: list[int],
    home_goalie: bool,
    away_goalie: bool,
    start: int,
    end: int,
) -> None:
    """A swap of the two teams swaps the two strengths, and one team never gets both sides."""
    stint = Stint(
        1,
        start,
        end,
        tuple(sorted(set(home))),
        tuple(sorted(set(away))),
        (90,) if home_goalie else (),
        (91,) if away_goalie else (),
    )
    swapped = Stint(
        1,
        start,
        end,
        stint.away_skaters,
        stint.home_skaters,
        stint.away_goalies,
        stint.home_goalies,
    )
    mine = strength_of(stint)
    assert strength_of(swapped) == (mine[1], mine[0])
    assert mine in (
        (EVEN_STRENGTH, EVEN_STRENGTH),
        (POWER_PLAY, SHORT_HANDED),
        (SHORT_HANDED, POWER_PLAY),
    )


stints_strategy = st.lists(
    st.tuples(
        st.integers(1, 2),
        st.tuples(st.integers(0, 1200), st.integers(0, 1200)).map(lambda p: (min(p), max(p))),
        st.lists(players, max_size=4),
        st.lists(players, max_size=4),
        st.booleans(),
        st.booleans(),
    ),
    max_size=8,
)


@given(stints_strategy)
def test_the_three_strengths_of_a_player_sum_to_its_stint_time(
    raw: list[tuple[int, tuple[int, int], list[int], list[int], bool, bool]],
) -> None:
    """A lost or an invented second at a stint boundary shows in the sum of the strengths."""
    stints = [
        Stint(
            period,
            start,
            end,
            tuple(sorted(set(home))),
            tuple(sorted(set(away))),
            (90,) if home_goalie else (),
            (91,) if away_goalie else (),
        )
        for period, (start, end), home, away, home_goalie, away_goalie in raw
    ]
    found = stint_strengths(stints, {})
    total: dict[int, int] = {}
    for stint in stints:
        for player in (*stint.home_skaters, *stint.away_skaters):
            total[player] = total.get(player, 0) + stint.end - stint.start
    for player, row in found.items():
        assert row.pp_seconds + row.sh_seconds + row.es_seconds == total[player]


@given(
    st.lists(st.tuples(players, st.sampled_from([HOME, AWAY]), seconds, seconds), max_size=12),
    st.sets(players),
)
def test_a_goalie_of_the_caller_gets_no_shift_count(
    raw: list[tuple[int, str, int, int]], goalies: set[int]
) -> None:
    intervals = [Interval(player, team, 1, start, end) for player, team, start, end in raw]
    counts = merged_shift_counts(intervals, goalies)
    assert not (set(counts) & goalies)


espn_strategy = st.tuples(players, seconds, seconds, seconds, seconds, st.integers(0, 20))


@given(
    st.lists(espn_strategy, max_size=8, unique_by=lambda row: row[0]),
    st.integers(0, 10),
)
def test_a_difference_level_with_the_tolerance_passes(
    raw: list[tuple[int, int, int, int, int, int]], tolerance: int
) -> None:
    """Each strength differs by exactly the tolerance, and the count by its own tolerance."""
    espn = [EspnStrength(*row) for row in raw]
    stints = {
        row.player: StintStrength(
            row.player,
            row.pp_toi + tolerance,
            row.sh_toi - tolerance if row.sh_toi >= tolerance else row.sh_toi,
            row.es_toi,
            row.shifts + SHIFT_COUNT_TOLERANCE,
        )
        for row in espn
    }
    result = check_strength_toi(espn, stints, tolerance_s=tolerance)
    assert result.passed is bool(espn)
