"""Tests of the walk-forward evaluation of the ice time forecast (#55)."""

import math
from statistics import NormalDist

import pytest
from hypothesis import Phase, given, settings
from hypothesis import strategies as st
from toi_support import skater_game

from hockey_model.backtest.toi_eval import (
    INTERVAL_SHARE,
    Plan,
    central_interval,
    evaluate,
    normal_log_score,
    slices_of,
    verdict,
)
from hockey_model.player_model.toi_state import SkaterGame

PLAN = Plan(score=(20242025, 20252026), primary=(20252026, 20252026))
# No shrinking: a failing mutant must stop the run quickly (see the mutation gate).
NO_SHRINK = settings(phases=(Phase.generate,))
PLAYERS = tuple(range(1, 19))
# A bootstrap interval needs at least 160 games.
DAYS = 170


def _games(season: int, days: int = DAYS) -> list[SkaterGame]:
    """One team of 18 whose players swing around their own level."""
    return [
        skater_game(
            day,
            player=player,
            season=season,
            seconds=600 + 30 * player + (60 if (day + player) % 2 else -60),
            split=(500 + 30 * player + (60 if (day + player) % 2 else -60), 60, 40),
            group="D" if player > 12 else "F",
        )
        for day in range(days)
        for player in PLAYERS
    ]


@pytest.fixture(scope="module")
def result() -> dict:
    games = [g for season in (20222023, 20232024, 20242025, 20252026) for g in _games(season)]
    return evaluate(games, PLAN)


def test_the_log_score_matches_the_density_of_the_truncated_normal() -> None:
    # At the location the density of a normal is 1 / (sd * sqrt(2 pi)), and half of the mass
    # of a normal at 0 lies above 0.
    assert normal_log_score(0, mean=0.0, sd=10.0) == pytest.approx(
        math.log(10.0 * math.sqrt(2 * math.pi)) - math.log(2.0)
    )
    assert normal_log_score(1000, mean=1000.0, sd=10.0) == pytest.approx(
        math.log(10.0 * math.sqrt(2 * math.pi))
    )


def test_a_far_value_keeps_a_finite_score() -> None:
    assert math.isfinite(normal_log_score(3000, mean=0.0, sd=0.0))


def test_the_central_interval_stays_above_zero() -> None:
    low, high = central_interval(mean=0.0, sd=100.0)

    assert 0 < low < high
    far_low, far_high = central_interval(mean=1000.0, sd=100.0)
    assert (far_low, far_high) == pytest.approx((871.84, 1128.16), abs=0.1)


@pytest.mark.parametrize(
    ("seconds", "teams", "found"),
    [
        ([900] * 20, ["TOR"] * 10, ()),
        ([900] * 4, ["TOR"] * 4, ("sparse",)),
        ([700] * 10 + [900] * 5, ["TOR"] * 10, ("role_change",)),
        ([900] * 20, ["BOS"] + ["TOR"] * 9, ("traded",)),
    ],
)
def test_each_slice_reads_earlier_games_only(
    seconds: list[int], teams: list[str], found: tuple[str, ...]
) -> None:
    assert slices_of(seconds, len(seconds), teams, "TOR") == found


def test_the_scores_cover_each_series_estimator_and_scope(result: dict) -> None:
    for scope in ("primary", "all"):
        for series in ("all", "ev", "pp", "sh"):
            entry = result["scores"][scope][series]["all"]
            assert {"model", "last_game", "last_10", "scaled"} <= set(entry["estimators"])
            seasons = 1 if scope == "primary" else 2
            assert entry["rows"] == len(PLAYERS) * DAYS * seasons


def test_the_model_beats_the_last_game_on_a_swinging_series(result: dict) -> None:
    entry = result["scores"]["primary"]["all"]["all"]

    model = entry["estimators"]["model"]["mae"]
    last = entry["estimators"]["last_game"]["mae"]
    assert model < last
    difference = entry["differences"]["model_minus_last_game"]["mae"]
    assert difference["interval"][1] < 0


def test_the_verdict_needs_both_baselines_below_zero(result: dict) -> None:
    assert set(result["verdicts"]) == {"all", "ev", "pp", "sh"}
    below = {"mae": {"mean_difference": -2.0, "interval": [-3.0, -1.0]}}
    across = {"mae": {"mean_difference": -2.0, "interval": [-3.0, 1.0]}}
    both = {"model_minus_last_game": below, "model_minus_last_10": below}

    assert verdict(both) == "supported"
    assert verdict(both | {"model_minus_last_10": across}) == "not supported"
    none = {"mae": {"mean_difference": -2.0, "interval": None}}
    assert verdict(both | {"model_minus_last_10": none}) == "no verdict: too few games"


def test_the_coverage_counts_games_and_rows_by_season(result: dict) -> None:
    assert result["coverage"]["20242025"] == {
        "games": DAYS,
        "rows": 3060,
        "rows_with_split": 3060,
        "team_games_scaled": DAYS,
        "team_games_outside_roster": 0,
    }


def test_a_team_outside_the_roster_range_is_counted() -> None:
    games = [g for g in _games(20242025) if g.nhl_id <= 12]
    games += [g for season in (20222023, 20232024) for g in _games(season)]

    result = evaluate(games, PLAN)

    assert result["coverage"]["20242025"]["team_games_outside_roster"] == DAYS


def test_no_game_after_the_last_scored_season_is_read() -> None:
    games = [g for season in (20222023, 20232024, 20242025, 20252026) for g in _games(season, 20)]
    later = _games(20262027, 20)

    assert evaluate([*games, *later], PLAN) == evaluate(games, PLAN)


@given(
    st.floats(min_value=0.0, max_value=3000.0, allow_nan=False),
    st.floats(min_value=100.0, max_value=1000.0, allow_nan=False),
    st.floats(min_value=1.0, max_value=400.0, allow_nan=False),
)
@NO_SHRINK
def test_the_score_is_least_at_the_location(observed: float, mean: float, sd: float) -> None:
    at_mean = normal_log_score(mean, mean=mean, sd=sd)

    assert at_mean <= normal_log_score(observed, mean=mean, sd=sd) + 1e-9


@given(
    st.floats(min_value=0.0, max_value=3000.0, allow_nan=False),
    st.floats(min_value=1.0, max_value=500.0, allow_nan=False),
)
@NO_SHRINK
def test_the_interval_holds_the_registered_share_above_zero(mean: float, sd: float) -> None:
    low, high = central_interval(mean, sd)

    normal = NormalDist(mean, sd)
    above = 1.0 - normal.cdf(0.0)
    assert 0.0 <= low <= high
    assert (normal.cdf(high) - normal.cdf(low)) / above == pytest.approx(INTERVAL_SHARE)
