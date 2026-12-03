"""Tests for the penalty comparison of reconciled and incomplete games (#41)."""

import math
import sqlite3

import pytest
from events_support import GAME, reconciled_game

from hockey_model.store.strength_balance import GameBalance, balance_summary, game_balances


def test_a_game_counts_its_penalties_and_its_uneven_events(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE pbp_events SET situation_code = '1551'")
    store.execute(
        "UPDATE pbp_events SET situation_code = '1451' WHERE event_id IN"
        " (SELECT event_id FROM pbp_events WHERE period = 1)"
    )
    penalties, coded, uneven = store.execute(
        "SELECT SUM(type = 'penalty'), COUNT(1), SUM(period = 1) FROM pbp_events"
        " WHERE period_type != 'SO'"
    ).fetchone()

    (found,) = game_balances(store)

    assert (found.season, found.status) == (20252026, "reconciled")
    assert found.penalties == penalties > 0
    assert found.advantage_share == pytest.approx(uneven / coded)


def test_an_empty_net_event_is_no_advantage(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE pbp_events SET situation_code = '0651'")

    (found,) = game_balances(store)

    assert found.advantage_share == 0.0


def test_a_provisional_game_is_not_compared(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE event_status SET status = 'provisional' WHERE game_id = ?", (GAME,))

    assert game_balances(store) == []


def _game(season: int, status: str, penalties: int) -> GameBalance:
    return GameBalance(season, status, penalties, penalties / 100)


def test_the_summary_pools_the_games_and_gives_the_difference_its_error() -> None:
    games = [
        _game(20222023, "reconciled", 6),
        _game(20222023, "reconciled", 8),
        _game(20232024, "incomplete", 9),
        _game(20232024, "incomplete", 11),
    ]

    found = balance_summary(games, 20232024)

    pooled = found["pooled"]
    assert pooled["reconciled"] == {"games": 2, "penalties": 7.0, "advantage_share": 0.07}
    assert pooled["incomplete"]["penalties"] == 10.0
    assert pooled["penalty_difference"] == -3.0
    assert pooled["penalty_difference_se"] == pytest.approx(math.sqrt(2 / 2 + 2 / 2))
    assert found["seasons"]["20222023"]["incomplete"] is None


def test_the_summary_leaves_out_later_seasons() -> None:
    games = [_game(20252026, "reconciled", 6), _game(20262027, "reconciled", 20)]

    found = balance_summary(games, 20252026)

    assert list(found["seasons"]) == ["20252026"]
    assert found["pooled"]["penalty_difference"] is None
