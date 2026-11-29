"""Tests for the reconciliation checks 3 and 4 of the play-by-play and the shifts (#35)."""

import pytest

from hockey_model.reconcile import CheckResult
from hockey_model.reconcile_toi import (
    STRENGTH_TOI_TOLERANCE_S,
    TOI_TOLERANCE_S,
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


def _stint(
    home: tuple[int, ...] = (1, 2, 3),
    away: tuple[int, ...] = (11, 12, 13),
    start: int = 0,
    end: int = 30,
    goalies: bool = True,
) -> Stint:
    return Stint(
        1,
        start,
        end,
        home,
        away,
        (99,) if goalies else (),
        (98,) if goalies else (),
    )


def test_the_shift_time_of_a_skater_within_the_tolerance_passes() -> None:
    result = check_shift_toi([SkaterToi(1, 905, 900)], tolerance_s=5)
    assert result.passed
    assert result.name == "shift_toi"
    assert result.detail == {"tolerance": 5, "checked": 1}


def test_a_skater_outside_the_tolerance_fails_and_names_the_difference() -> None:
    result = check_shift_toi([SkaterToi(1, 905, 900), SkaterToi(2, 930, 900)], tolerance_s=5)
    assert not result.passed
    assert result.detail["total"] == 1
    assert result.detail["skaters"] == [
        {"player": 2, "shifts": 930, "boxscore": 900, "difference": 30}
    ]


def test_a_check_that_read_no_skater_fails() -> None:
    result = check_shift_toi([])
    assert not result.passed
    assert result.detail == {"reason": "no skater to check"}


def test_only_the_first_ten_differences_are_listed_and_the_total_is_kept() -> None:
    skaters = [SkaterToi(player, 0, 600) for player in range(1, 13)]
    result = check_shift_toi(skaters, tolerance_s=5)
    assert result.detail["total"] == 12
    assert len(_listed(result)) == 10


def test_the_default_tolerance_is_the_measured_constant() -> None:
    assert check_shift_toi([SkaterToi(1, TOI_TOLERANCE_S, 0)]).passed
    assert not check_shift_toi([SkaterToi(1, TOI_TOLERANCE_S + 1, 0)]).passed


def test_a_team_with_more_skaters_is_on_a_power_play() -> None:
    assert strength_of(_stint()) == ("ES", "ES")
    assert strength_of(_stint(home=(1, 2, 3, 4))) == ("PP", "SH")
    assert strength_of(_stint(away=(11, 12, 13, 14, 15))) == ("SH", "PP")


def test_both_pulled_goalies_do_not_change_the_strength() -> None:
    stint = _stint(home=(1, 2, 3, 4, 5), away=(11, 12, 13, 14, 15), goalies=False)
    assert strength_of(stint) == ("ES", "ES")


def test_a_goalie_pulled_against_four_skaters_is_even_strength() -> None:
    """The team removed its attack skater, so 5 skaters with no goalie meet 4 skaters evenly."""
    pulled = Stint(1, 0, 30, (1, 2, 3, 4, 5), (11, 12, 13, 14), (), (98,))
    assert strength_of(pulled) == ("ES", "ES")


def test_the_extra_attacker_of_a_pulled_goalie_does_not_count() -> None:
    """A team with no goalie has six skaters, and the sixth is the attacker who replaced it."""
    even = Stint(1, 0, 30, (1, 2, 3, 4, 5), (11, 12, 13, 14, 15, 16), (99,), ())
    assert strength_of(even) == ("ES", "ES")
    short = Stint(1, 0, 30, (1, 2, 3, 4, 5), (11, 12, 13, 14, 15), (99,), ())
    assert strength_of(short) == ("PP", "SH")


def test_the_time_by_strength_sums_each_stint_of_a_skater() -> None:
    stints = [
        _stint(home=(1, 2, 3), away=(11, 12), start=0, end=30),
        _stint(home=(1, 2), away=(11, 12, 13), start=30, end=50),
    ]
    found = stint_strengths(stints, {1: 2, 2: 2, 11: 2, 12: 2})
    assert found[1] == StintStrength(1, pp_seconds=30, sh_seconds=20, es_seconds=0, shifts=2)
    assert found[11] == StintStrength(11, pp_seconds=20, sh_seconds=30, es_seconds=0, shifts=2)


def test_a_skater_that_the_count_does_not_name_gets_no_shift() -> None:
    found = stint_strengths([_stint()], {})
    assert found[1].shifts == 0


def test_the_merged_shift_count_merges_the_repeats_of_a_shift() -> None:
    intervals = [
        Interval(1, HOME, 1, 0, 30),
        Interval(1, HOME, 1, 20, 40),
        Interval(2, HOME, 1, 0, 30),
    ]
    assert merged_shift_counts(intervals, {}) == {1: 1, 2: 1}


def test_the_merged_shift_count_leaves_out_the_goalies() -> None:
    intervals = [Interval(99, HOME, 1, 0, 1200), Interval(1, HOME, 1, 0, 30)]
    assert merged_shift_counts(intervals, {99}) == {1: 1}


def test_a_shift_that_the_feed_splits_at_a_period_end_counts_twice() -> None:
    """The feed splits the shift, so the stints count two where ESPN counts one.

    docs/research/2026-11-29-pbp-shift-backfill.md measured 6 of 2,046 joined skater rows with
    such a split, and each of them differs from the ESPN count by one.
    """
    intervals = [Interval(1, HOME, 1, 1188, 1200), Interval(1, HOME, 2, 1200, 1257)]
    assert merged_shift_counts(intervals, {}) == {1: 2}


def test_a_shift_that_starts_after_a_period_end_is_another_shift() -> None:
    intervals = [Interval(1, HOME, 1, 1188, 1200), Interval(1, HOME, 2, 1205, 1257)]
    assert merged_shift_counts(intervals, {}) == {1: 2}


def _listed(result: CheckResult) -> list[dict[str, object]]:
    """Return the differences that the result lists."""
    listed = result.detail["skaters"]
    assert isinstance(listed, list)
    return listed


def _espn(**overrides: int) -> EspnStrength:
    values = {"player": 1, "toi": 600, "pp_toi": 100, "sh_toi": 50, "es_toi": 450, "shifts": 18}
    values.update(overrides)
    return EspnStrength(**values)


def _mine(**overrides: int) -> StintStrength:
    values = {"player": 1, "pp_seconds": 100, "sh_seconds": 50, "es_seconds": 450, "shifts": 18}
    values.update(overrides)
    return StintStrength(**values)


def test_the_strength_time_and_shift_count_within_the_tolerance_pass() -> None:
    result = check_strength_toi([_espn()], {1: _mine()}, tolerance_s=5)
    assert result.passed
    assert result.name == "strength_toi"
    assert result.detail == {"tolerance": 5, "checked": 1}


@pytest.mark.parametrize("strength", ["es", "pp", "sh"])
def test_a_strength_outside_the_tolerance_fails(strength: str) -> None:
    result = check_strength_toi([_espn()], {1: _mine(**{f"{strength}_seconds": 0})}, tolerance_s=5)
    assert not result.passed
    assert result.detail["total"] == 1
    assert _listed(result)[0]["strength"] == strength.upper()


def test_a_shift_count_that_differs_by_one_passes() -> None:
    """The feed splits a shift at a period end, so the count is off by one on some skaters."""
    result = check_strength_toi([_espn(shifts=19)], {1: _mine()}, tolerance_s=5)
    assert result.passed


def test_a_shift_count_that_differs_by_more_than_one_fails() -> None:
    result = check_strength_toi([_espn(shifts=20)], {1: _mine()}, tolerance_s=5)
    assert not result.passed
    assert _listed(result)[0]["reason"] == "shifts"


def test_a_strength_that_espn_shows_as_zero_and_the_stints_too_passes() -> None:
    result = check_strength_toi([_espn(pp_toi=0)], {1: _mine(pp_seconds=0)}, tolerance_s=5)
    assert result.passed


def test_a_strength_that_espn_shows_as_zero_and_the_stints_do_not_fails() -> None:
    """ESPN writes a zero for power-play time, and the stints give 100 seconds of it."""
    result = check_strength_toi([_espn(pp_toi=0)], {1: _mine()}, tolerance_s=5)
    assert not result.passed
    assert _listed(result)[0]["strength"] == "PP"
    assert _listed(result)[0]["espn"] == 0


def test_an_espn_skater_with_no_shift_fails_when_it_played() -> None:
    result = check_strength_toi([_espn()], {})
    assert not result.passed
    assert result.detail["skaters"] == [{"player": 1, "reason": "no shift of the skater"}]


def test_an_espn_skater_with_time_and_no_shift_fails() -> None:
    """The skater has time on ice, so a shift chart that does not name it is a difference."""
    result = check_strength_toi([_espn(toi=300, pp_toi=0, sh_toi=0, es_toi=300, shifts=0)], {})
    assert not result.passed
    assert result.detail["skaters"] == [{"player": 1, "reason": "no shift of the skater"}]


def test_an_espn_skater_with_no_time_and_no_shift_of_the_stints_is_no_difference() -> None:
    zero = _espn(toi=0, pp_toi=0, sh_toi=0, es_toi=0, shifts=0)
    assert check_strength_toi([zero], {}).passed


def test_a_skater_that_did_not_join_the_roster_fails_the_check() -> None:
    unjoined = [{"espn_id": 5, "name": "Elias N. Pettersson", "team": "VAN", "reason": "shared"}]
    result = check_strength_toi([_espn()], {1: _mine()}, unjoined=unjoined)
    assert not result.passed
    assert result.detail["skaters"] == unjoined


def test_a_check_that_read_no_espn_skater_fails() -> None:
    result = check_strength_toi([], {})
    assert not result.passed
    assert result.detail == {"reason": "no ESPN skater to check"}


def test_the_default_strength_tolerance_is_the_measured_constant() -> None:
    mine = _mine(es_seconds=450 + STRENGTH_TOI_TOLERANCE_S)
    assert check_strength_toi([_espn()], {1: mine}).passed
    over = _mine(es_seconds=450 + STRENGTH_TOI_TOLERANCE_S + 1)
    assert not check_strength_toi([_espn()], {1: over}).passed


def test_a_goalie_of_the_caller_is_left_out_even_with_a_skater_id_of_same_shape() -> None:
    """The caller names the goalies. The count does not infer a goalie from an id."""
    intervals = [Interval(8478402, HOME, 1, 0, 30), Interval(8475166, AWAY, 1, 0, 30)]
    assert merged_shift_counts(intervals, {8475166}) == {8478402: 1}
