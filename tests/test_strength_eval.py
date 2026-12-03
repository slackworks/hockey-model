"""Tests for the walk-forward evaluation of the strength rates (#41)."""

import math
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest
from seeding import add_game
from strength_support import FIRST, strength_game

from hockey_model.backtest.strength_eval import (
    AGGREGATE_GRID,
    STRENGTH_GRID,
    Forecaster,
    GoalGame,
    Plan,
    check_split_data,
    count_log_score,
    goal_games,
    select_settings,
)
from hockey_model.backtest.strength_report import (
    evaluate_strength,
    paired,
    score_strength,
)
from hockey_model.game_model.strength_classes import StrengthClass
from hockey_model.game_model.strength_rates import NO_LEAGUE, Settings, StrengthForecast
from hockey_model.sources.nhl import GameRow
from hockey_model.store.reads import LATEST_GAME, final_games_before
from hockey_model.store.strength_reads import StrengthRead

C = StrengthClass


def _goal_game(
    day: int,
    season: int,
    observed: tuple[int, int] = (3, 2),
    teams: tuple[str, str] = ("EDM", "LAK"),
) -> GoalGame:
    start = FIRST + timedelta(days=day)
    row = GameRow(day + 1000, season, 2, start, *teams, "OFF", *observed, "REG")
    return GoalGame(row, observed, StrengthForecast(2.5, 3.5))


def test_the_count_log_score_is_the_negative_poisson_log_chance() -> None:
    assert count_log_score(2.0, 3) == pytest.approx(-math.log(math.exp(-2.0) * 2.0**3 / 6))


def test_the_count_log_score_floors_a_mean_of_zero() -> None:
    assert math.isfinite(count_log_score(0.0, 4))


def test_the_grids_hold_every_registered_setting_once() -> None:
    assert len(set(STRENGTH_GRID)) == len(STRENGTH_GRID) == 3 * 5 * 5
    assert len(set(AGGREGATE_GRID)) == len(AGGREGATE_GRID) == 3 * 5


def test_a_season_reads_league_values_from_earlier_seasons_only() -> None:
    history = [strength_game(d, season=20192020) for d in range(12)]
    later = [strength_game(100 + d, season=20202021) for d in range(12)]
    settings = Settings(82, 2900.0, 300.0)

    first, second = Forecaster([*history, *later]).forecasts(
        [_goal_game(50, 20192020), _goal_game(200, 20202021)], settings
    )

    assert first.fallback == NO_LEAGUE
    assert second.fallback is None


def test_a_game_with_no_split_data_takes_its_v1_rates() -> None:
    (found,) = Forecaster([]).forecasts([_goal_game(1, 20202021)], Settings(20, 1.0, 1.0))

    assert (found.home_goals, found.away_goals) == (2.5, 3.5)


def test_the_selection_takes_the_setting_with_the_lowest_score() -> None:
    # EDM scores more than the league, so the weak prior forecasts its goals best.
    even = {C.EV5: (3600, 2)}
    history = [
        strength_game(d, home_side={C.EV5: (3600, 5)}, away_goals={C.EV5: 2}, season=20192020)
        for d in range(12)
    ]
    others = [
        strength_game(d, "BOS", "NYR", home_side=even, away_goals={C.EV5: 2}, season=20192020)
        for d in range(12)
    ]
    grid = (Settings(82, 10_000_000.0, 1.0), Settings(82, 100.0, 1.0))
    scored = [_goal_game(100, 20202021, observed=(4, 2), teams=("EDM", "BOS"))]

    settings, score = select_settings(Forecaster([*history, *others]), scored, grid)

    assert settings == grid[1]
    assert score > 0


def test_the_selection_with_no_game_raises() -> None:
    with pytest.raises(ValueError, match="no game in the selection seasons"):
        select_settings(Forecaster([]), [], STRENGTH_GRID)


def test_a_forecast_set_that_is_mostly_fallback_raises() -> None:
    real, fallback = StrengthForecast(1, 1), StrengthForecast(1, 1, "no data")

    check_split_data([real, real, real, fallback], "test games")
    with pytest.raises(ValueError, match="2 of 4 games of the test games took the v1 fallback"):
        check_split_data([real, real, fallback, fallback], "test games")


def test_equal_losses_give_a_difference_of_exactly_zero() -> None:
    losses = [0.1 * (i % 7) for i in range(200)]

    assert paired(losses, losses) == {"mean_difference": 0.0, "interval": [0.0, 0.0]}


def test_goal_games_leave_out_the_shootout_goal(store: sqlite3.Connection) -> None:
    add_game(
        store, 2025020001, "2025-10-08T23:00:00.000000+00:00", home="EDM", away="LAK", score=(3, 4)
    )
    store.execute("UPDATE games SET last_period = 'SO'")

    (found,) = goal_games(store, 20252026, 20252026)

    assert found.observed == (3, 3)


def _seed_seasons(conn: sqlite3.Connection, per_season: int = 200) -> None:
    teams = ("EDM", "LAK", "BOS", "NYR")
    for year in (2015, 2016, 2017):
        for number in range(per_season):
            start = FIRST.replace(year=year) + timedelta(hours=12 * number)
            home, away = teams[number % 4], teams[(number + 1 + number // 4 % 3) % 4]
            score = (4, 2) if number % 3 else (1, 3)
            add_game(
                conn,
                year * 1_000_000 + 20_000 + number,
                start.isoformat(timespec="microseconds"),
                home=home,
                away=away,
                score=score,
                season=year * 10_000 + year + 1,
            )


PLAN = Plan(
    select=(20162017, 20162017),
    score=(20162017, 20172018),
    primary=(20172018, 20172018),
    fit_first=20152016,
)


def _split_data(conn: sqlite3.Connection) -> StrengthRead:
    """Return strength totals for every seeded game."""
    return StrengthRead(
        tuple(
            replace(
                strength_game(0, g.home, g.away, season=g.season),
                game_id=g.game_id,
                start=g.start,
            )
            for g in final_games_before(conn, LATEST_GAME)
        ),
        {(20152016, "status incomplete"): 3},
    )


def test_the_evaluation_scores_every_estimator_and_lists_each_season(
    store: sqlite3.Connection,
) -> None:
    _seed_seasons(store)

    found = score_strength(store, _split_data(store), PLAN)

    assert found["goals"]["primary"]["games"] == 200
    assert set(found["goals"]["primary"]["estimators"]) == {"v1", "aggregate", "strength"}
    assert found["wins"]["primary"]["games"] == 200
    assert set(found["wins"]["all"]["candidates"]) == {
        "strength_xg,rest",
        "xg_form,strength_xg,rest",
        "aggregate_xg,rest",
    }
    history, scored = found["coverage"]["20152016"], found["coverage"]["20172018"]
    # The first season feeds the history only, and the report lists it.
    assert (history["scored_games"], history["strength_games"]) == (200, 200)
    assert history["excluded"] == {"status incomplete": 3}
    assert scored["fallback_games"] == 0
    assert scored["v1_substituted"] == 200
    assert scored["other_share"] == 0.0
    # The seeded store holds no play-by-play, so no game is compared.
    assert found["balance"]["seasons"] == {}


def test_a_store_with_no_split_data_raises_instead_of_a_verdict(
    store: sqlite3.Connection,
) -> None:
    _seed_seasons(store)

    with pytest.raises(ValueError, match="took the v1 fallback"):
        evaluate_strength(store, PLAN)


def test_a_primary_season_with_no_game_raises(store: sqlite3.Connection) -> None:
    _seed_seasons(store)

    with pytest.raises(ValueError, match="no final game of season 20182019"):
        score_strength(store, StrengthRead((), {}), replace(PLAN, primary=(20172018, 20182019)))
