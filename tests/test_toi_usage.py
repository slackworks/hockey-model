"""Tests of the store reads of the ice time forecast (#55)."""

import json
import sqlite3
from datetime import timedelta

import pytest
from events_support import GAME, START, reconciled_game
from seeding import add_game, utc

from hockey_model.player_model.usage import player_groups, skater_games
from hockey_model.sources.nhl import BoxscoreRows, PlayerRow, SkaterRow
from hockey_model.store.nhl_writes import write_boxscore
from hockey_model.store.reads import RESULT_DELAY
from hockey_model.types import HockeyModelError

SEASONS = (20252026, 20252026)
LATER = utc("2026-02-01T00:00")


def _box(store: sqlite3.Connection, game_id: int, position: str = "C", nhl_id: int = 7) -> None:
    rows = BoxscoreRows(
        game_id,
        "TOR",
        "BOS",
        [PlayerRow(nhl_id, "A Skater", position, "TOR")],
        [SkaterRow("TOR", nhl_id, 700, 0, 0)],
        [],
    )
    write_boxscore(store, game_id, rows, utc("2026-01-11T00:00"))


def test_a_reconciled_game_gives_the_time_of_each_strength_state(
    store: sqlite3.Connection,
) -> None:
    reconciled_game(store)

    rows = skater_games(store, SEASONS, LATER)

    assert len(rows) == 36
    assert {row.team for row in rows} == {"EDM", "LAK"}
    assert {row.group for row in rows} == {"F", "D"}
    for row in rows:
        assert row.split is not None
        # The stints agree with the boxscore within the tolerance of the reconciliation.
        assert abs(sum(row.split) - row.seconds) <= 5
    assert sum(row.split[1] for row in rows if row.split) > 0


@pytest.mark.parametrize(
    ("status", "passed", "has_split"),
    [("provisional", True, True), ("provisional", False, False), ("incomplete", True, False)],
)
def test_the_split_follows_the_event_status(
    store: sqlite3.Connection, status: str, passed: bool, has_split: bool
) -> None:
    reconciled_game(store)
    notes = json.dumps([{"check": "shift_toi", "passed": passed, "detail": {}}])
    store.execute("UPDATE event_status SET status = ?, notes = ?", (status, notes))

    rows = skater_games(store, SEASONS, LATER)

    assert {row.split is not None for row in rows} == {has_split}


def test_a_damaged_status_note_names_the_game_and_the_fix(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE event_status SET status = 'provisional', notes = '{'")

    with pytest.raises(HockeyModelError, match=f"game {GAME}.*store reconcile"):
        skater_games(store, SEASONS, LATER)


def test_a_game_with_no_event_status_has_no_split(store: sqlite3.Connection) -> None:
    add_game(store, 2025020001, "2025-10-08T23:00:00+00:00")
    _box(store, 2025020001)

    (row,) = skater_games(store, SEASONS, LATER)

    assert (row.nhl_id, row.seconds, row.group, row.split) == (7, 700, "F", None)


def test_a_game_that_was_not_over_at_the_cutoff_is_not_read(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    start = utc(START[:16])

    assert skater_games(store, SEASONS, start + RESULT_DELAY - timedelta(seconds=1)) == []
    assert len(skater_games(store, SEASONS, start + RESULT_DELAY)) == 36


def test_preseason_games_and_other_seasons_are_not_read(store: sqlite3.Connection) -> None:
    add_game(store, 2025010001, "2025-09-28T23:00:00+00:00", game_type=1)
    add_game(store, 2024020001, "2024-10-08T23:00:00+00:00", season=20242025)
    _box(store, 2025010001)
    _box(store, 2024020001)

    assert skater_games(store, SEASONS, LATER) == []


def test_a_goalie_listed_among_the_skaters_is_left_out(store: sqlite3.Connection) -> None:
    add_game(store, 2025020001, "2025-10-08T23:00:00+00:00")
    _box(store, 2025020001, position="G")

    assert skater_games(store, SEASONS, LATER) == []


def test_a_skater_with_no_position_names_the_player(store: sqlite3.Connection) -> None:
    add_game(store, 2025020001, "2025-10-08T23:00:00+00:00")
    _box(store, 2025020001)
    store.execute("DELETE FROM players")

    with pytest.raises(HockeyModelError, match="player 7 of game 2025020001 has no position"):
        skater_games(store, SEASONS, LATER)


def test_the_groups_cover_every_stored_player(store: sqlite3.Connection) -> None:
    for number, position in enumerate(("C", "L", "R", "D", "G"), start=1):
        add_game(store, 2025020000 + number, "2025-10-08T23:00:00+00:00")
        _box(store, 2025020000 + number, position=position, nhl_id=number)

    assert player_groups(store) == {1: "F", 2: "F", 3: "F", 4: "D", 5: "G"}
