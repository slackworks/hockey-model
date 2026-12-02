"""Tests for the input checks and the missing-input counts of the #78 joint test."""

import sqlite3
from pathlib import Path

import pytest
from market_gap_support import coverage, data, round_script
from seeding import add_game, add_goalie_form, add_team_form, fresh_store

from hockey_model.game_model.features import GoalieMode
from hockey_model.game_model.training import training_rows

SEASONS = (20242025, 20252026)
PLAN = round_script.RoundPlan(
    fit_first=SEASONS[0],
    tune=(SEASONS[0], SEASONS[0]),
    scored=(SEASONS[1], SEASONS[1]),
    windows=(("2025-26", (SEASONS[1],)),),
)


@pytest.fixture
def conn(tmp_path: Path):
    with fresh_store(tmp_path) as connection:
        yield connection


def _game(conn: sqlite3.Connection, game_id: int, start: str, season: int, kind: int = 2):
    row = add_game(conn, game_id, start, season=season, game_type=kind)
    add_team_form(conn, game_id, "TOR", 3.0, 1.0)
    add_team_form(conn, game_id, "BOS", 1.0, 3.0)
    return row


def _rows(conn: sqlite3.Connection) -> list:
    return training_rows(
        conn, SEASONS[0], SEASONS[1], GoalieMode.ACTUAL, SEASONS[0], names=("rest",)
    )


def test_a_planned_season_without_games_is_refused(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-10T00:00", SEASONS[1])
    with pytest.raises(ValueError, match="season 20242025 has no games"):
        coverage.check_inputs(_rows(conn), data.load_team_games(conn, SEASONS[1]), PLAN)


def test_a_game_without_two_team_rows_is_refused(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2025-01-10T00:00", SEASONS[0])
    add_game(conn, 2, "2026-01-10T00:00", season=SEASONS[1])
    add_team_form(conn, 2, "TOR", 3.0, 1.0)
    with pytest.raises(ValueError, match="game 2 has 1 MoneyPuck team rows"):
        coverage.check_inputs(_rows(conn), data.load_team_games(conn, SEASONS[1]), PLAN)


def test_a_team_row_of_another_game_is_refused(conn: sqlite3.Connection) -> None:
    add_game(conn, 1, "2026-01-10T00:00")
    add_team_form(conn, 1, "MTL", 3.0, 1.0)
    with pytest.raises(ValueError, match="is not 'TOR' or 'BOS'"):
        data.load_team_games(conn, SEASONS[1])


def test_missing_inputs_are_counted_for_each_season(conn: sqlite3.Connection) -> None:
    first = _game(conn, 1, "2025-01-10T00:00", SEASONS[0])
    add_goalie_form(conn, 1, 31, 3.0, 1)
    second = _game(conn, 2, "2026-01-10T00:00", SEASONS[1])
    teams = data.load_team_games(conn, SEASONS[1])
    goalies = data.load_goalie_games(conn, SEASONS[1])
    games = [r.game for r in _rows(conn)]
    assert [g.game_id for g in games] == [first.game_id, second.game_id]
    starters = {1: (31, None), 2: (31, 99)}
    counts = coverage.input_coverage("actual", games, teams, goalies, starters)
    assert counts == [
        {
            "run": "actual",
            "season": SEASONS[0],
            "games": 1,
            "team_sides_without_history": 2,
            "starters_missing": 1,
            "starters_without_history": 1,
        },
        {
            "run": "actual",
            "season": SEASONS[1],
            "games": 1,
            "team_sides_without_history": 0,
            "starters_missing": 0,
            "starters_without_history": 1,
        },
    ]


def test_games_without_goalie_rows_are_counted_by_game_type(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-10T00:00", SEASONS[1])
    add_goalie_form(conn, 1, 31, 3.0, 1)
    _game(conn, 2, "2026-05-10T00:00", SEASONS[1], kind=3)
    assert coverage.goalie_row_gaps(conn, SEASONS[0], SEASONS[1]) == [
        {"game_type": 2, "final_games": 1, "games_without_goalie_rows": 0},
        {"game_type": 3, "final_games": 1, "games_without_goalie_rows": 1},
    ]
