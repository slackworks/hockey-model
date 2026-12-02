"""Tests for the store readers and per-game values of the #78 joint test."""

import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from market_gap_support import data, features
from seeding import FETCHED, add_game, add_goalie, add_goalie_form, add_team_form, fresh_store

from hockey_model.sources.nhl import GameRow
from hockey_model.store.nhl_writes import write_games

PRIOR = features.GoaliePrior(-0.05, 0.01, 100.0)


def _game(conn: sqlite3.Connection, game_id: int, start: str, season: int = 20252026) -> GameRow:
    """Store TOR at home against BOS, with TOR taking three of four expected goals."""
    row = add_game(conn, game_id, start, season=season)
    add_team_form(conn, game_id, "TOR", 3.0, 1.0)
    add_team_form(conn, game_id, "BOS", 1.0, 3.0)
    add_goalie(conn, game_id, "TOR", 31, "Home Goalie")
    add_goalie(conn, game_id, "BOS", 41, "Away Goalie")
    add_goalie_form(conn, game_id, 31, 3.0, 1)
    add_goalie_form(conn, game_id, 41, 3.0, 5)
    return row


@pytest.fixture
def conn(tmp_path: Path):
    with fresh_store(tmp_path) as connection:
        yield connection


def test_loaders_leave_out_seasons_after_the_last_one(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-10T00:00")
    _game(conn, 2, "2026-10-10T00:00", season=20262027)
    assert {g.game_id for g in data.load_team_games(conn, 20252026)} == {1}
    assert {g.season for g in data.load_goalie_games(conn, 20252026)} == {20252026}


def test_team_games_name_the_opponent_and_the_home_side(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-10T00:00")
    by_team = {g.team: g for g in data.load_team_games(conn, 20252026)}
    assert (by_team["TOR"].opponent, by_team["TOR"].home) == ("BOS", True)
    assert (by_team["BOS"].opponent, by_team["BOS"].home) == ("TOR", False)
    assert (by_team["TOR"].goals_for, by_team["BOS"].goals_for) == (3, 2)


def test_a_shootout_adds_no_goal(conn: sqlite3.Connection) -> None:
    row = _game(conn, 1, "2026-01-10T00:00")
    write_games(conn, [replace(row, last_period="SO")], FETCHED + timedelta(days=1))
    by_team = {g.team: g for g in data.load_team_games(conn, 20252026)}
    assert (by_team["TOR"].goals_for, by_team["BOS"].goals_for) == (2, 2)


def _mirrored_game(conn: sqlite3.Connection, game_id: int, start: str) -> None:
    """Store BOS at home against TOR, with TOR still taking three of four expected goals."""
    add_game(conn, game_id, start, "BOS", "TOR")
    add_team_form(conn, game_id, "TOR", 3.0, 1.0)
    add_team_form(conn, game_id, "BOS", 1.0, 3.0)


def _two_dated_games(conn: sqlite3.Connection) -> list[GameRow]:
    _game(conn, 1, "2026-01-10T00:00")
    _mirrored_game(conn, 9, "2026-01-12T00:00")
    return [_game(conn, 2, "2026-01-20T00:00")]


def _values(conn: sqlite3.Connection, games: list[GameRow]) -> tuple[dict, dict, dict]:
    teams = data.load_team_games(conn, 20252026)
    goalies = data.load_goalie_games(conn, 20252026)
    starters = {g.game_id: (31, 41) for g in games}
    return (
        data.xg_decay_values(games, teams, 10.0, 0.0),
        data.rating_values(games, teams, ridge=1.0, half_life_days=120.0),
        data.goalie_values(games, starters, goalies, PRIOR, None),
    )


def test_no_value_reads_a_game_after_the_start(conn: sqlite3.Connection) -> None:
    games = _two_dated_games(conn)
    before = _values(conn, games)
    _game(conn, 3, "2026-01-30T00:00")
    assert _values(conn, games) == before


def test_values_follow_the_stronger_side(conn: sqlite3.Connection) -> None:
    decay, ratings, goalie = _values(conn, _two_dated_games(conn))
    assert decay[2] == pytest.approx(0.75 - 0.25)
    assert ratings[2].difference > 0.1
    assert goalie[2] > 0


def test_a_game_that_ended_too_late_is_not_read(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-10T00:00")
    games = [_game(conn, 2, "2026-01-10T02:00")]
    teams = data.load_team_games(conn, 20252026)
    assert data.xg_decay_values(games, teams, 10.0, 0.0) == {2: 0.0}


def test_a_missing_starter_gives_a_neutral_goalie_value(conn: sqlite3.Connection) -> None:
    games = _two_dated_games(conn)
    goalies = data.load_goalie_games(conn, 20252026)
    assert data.goalie_values(games, {2: (31, None)}, goalies, PRIOR, None) == {2: 0.0}


def test_a_goalie_without_history_gets_the_new_prior(conn: sqlite3.Connection) -> None:
    games = _two_dated_games(conn)
    goalies = data.load_goalie_games(conn, 20252026)
    values = data.goalie_values(games, {2: (99, 98)}, goalies, PRIOR, None)
    assert values == {2: 0.0}
    mixed = data.goalie_values(games, {2: (99, 41)}, goalies, PRIOR, None)
    # Goalie 41 let in two more than expected, so the unknown home goalie rates higher.
    assert mixed[2] > PRIOR.new_mean


def test_starters_come_from_the_boxscore_or_the_estimate(conn: sqlite3.Connection) -> None:
    games = _two_dated_games(conn)
    assert data.starter_ids(conn, games, guess=False) == {2: (31, 41)}
    assert data.starter_ids(conn, games, guess=True) == {2: (31, 41)}


def test_goalie_seasons_sum_the_appearances(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2025-01-10T00:00", season=20242025)
    _game(conn, 2, "2026-01-10T00:00")
    _game(conn, 3, "2026-01-12T00:00")
    goalies = data.load_goalie_games(conn, 20252026)
    seasons = data.goalie_seasons(goalies, 20252026, 20252026)
    assert sorted((s.saved, s.exposure, s.new) for s in seasons) == [
        (-4.0, 6.0, False),
        (4.0, 6.0, False),
    ]


def test_next_season_score_prefers_the_prior_that_fits(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2025-01-10T00:00", season=20242025)
    _game(conn, 2, "2026-01-10T00:00")
    goalies = data.load_goalie_games(conn, 20252026)
    weak = data.next_season_nll(goalies, replace(PRIOR, strength=1.0), None, (20252026, 20252026))
    strong = data.next_season_nll(goalies, replace(PRIOR, strength=1e4), None, (20252026, 20252026))
    assert weak != strong


def test_ratings_refit_by_week(conn: sqlite3.Connection) -> None:
    _game(conn, 1, "2026-01-01T00:00")
    _mirrored_game(conn, 9, "2026-01-02T00:00")
    first = _game(conn, 2, "2026-01-04T00:00")
    same_week = _game(conn, 3, "2026-01-07T00:00")
    next_week = _game(conn, 4, "2026-01-13T00:00")
    teams = data.load_team_games(conn, 20252026)
    games = [first, same_week, next_week]
    ratings = data.rating_values(games, teams, ridge=1.0, half_life_days=120.0)
    assert ratings[3].difference == ratings[2].difference
    assert ratings[4].difference != ratings[2].difference
