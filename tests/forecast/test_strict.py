"""A strict export fails when the store cannot show what it held at the time (#36)."""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from forecast_support import export, seed_forecast
from seeding import add_game, add_goalie, add_goalie_form, add_team_form, utc

from hockey_model.forecast.replay import replay_forecast
from hockey_model.types import HockeyModelError

AS_OF = utc("2026-01-20T11:00")
IN_TIME = utc("2026-01-13T00:00")
LATE = utc("2026-01-20T11:30")


def test_a_strict_forecast_keeps_only_the_rows_of_its_time(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store, IN_TIME)
    before = json.loads(export(store, tmp_path / "a", mode="strict", as_of=AS_OF).read_text())
    add_game(store, 3, "2026-01-12T00:00", "TOR", "BOS", score=(0, 9), fetched_at=LATE)
    add_team_form(store, 3, "TOR", 0.1, 8.0, fetched_at=LATE)
    path = export(store, tmp_path / "b", mode="strict", as_of=AS_OF)
    after = json.loads(path.read_text())

    assert after["snapshot"]["sha256"] == before["snapshot"]["sha256"]
    assert after["games"] == before["games"]
    assert replay_forecast(path).match


def _late_game(conn: sqlite3.Connection) -> None:
    add_game(conn, 4, "2026-01-05T00:00", "TOR", "BOS", fetched_at=LATE)


def _late_goalie(conn: sqlite3.Connection) -> None:
    add_game(conn, 5, "2026-01-01T00:00", "TOR", "BOS", fetched_at=IN_TIME)
    add_goalie(conn, 5, "TOR", 101, "Joseph Woll", fetched_at=LATE)


def _late_moneypuck(conn: sqlite3.Connection) -> None:
    add_game(conn, 5, "2026-01-01T00:00", "TOR", "BOS", fetched_at=IN_TIME)
    add_team_form(conn, 5, "TOR", 1.0, 1.0, fetched_at=LATE)


def _late_goalie_of_one_team(conn: sqlite3.Connection) -> None:
    add_game(conn, 5, "2026-01-01T00:00", "TOR", "BOS", fetched_at=IN_TIME)
    add_goalie(conn, 5, "TOR", 101, "Joseph Woll", fetched_at=IN_TIME)
    add_goalie(conn, 5, "BOS", 201, "Jeremy Swayman", fetched_at=LATE)


def _late_moneypuck_of_one_team(conn: sqlite3.Connection) -> None:
    add_game(conn, 5, "2026-01-01T00:00", "TOR", "BOS", fetched_at=IN_TIME)
    add_team_form(conn, 5, "TOR", 1.0, 1.0, fetched_at=IN_TIME)
    add_team_form(conn, 5, "BOS", 1.0, 1.0, fetched_at=LATE)


def _late_moneypuck_of_one_goalie(conn: sqlite3.Connection) -> None:
    add_game(conn, 5, "2026-01-01T00:00", "TOR", "BOS", fetched_at=IN_TIME)
    add_goalie_form(conn, 5, 101, 1.0, 1, fetched_at=IN_TIME)
    add_goalie_form(conn, 5, 201, 1.0, 1, fetched_at=LATE)


@pytest.mark.parametrize(
    "add",
    [
        _late_game,
        _late_goalie,
        _late_moneypuck,
        _late_goalie_of_one_team,
        _late_moneypuck_of_one_team,
        _late_moneypuck_of_one_goalie,
    ],
)
def test_a_backfill_after_as_of_is_refused(
    store: sqlite3.Connection, tmp_path: Path, add: Callable[[sqlite3.Connection], None]
) -> None:
    seed_forecast(store, IN_TIME)
    add(store)

    with pytest.raises(HockeyModelError, match="first read after as_of"):
        export(store, tmp_path, mode="strict", as_of=AS_OF)


def test_a_predicted_game_first_read_after_as_of_is_refused(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store, IN_TIME)
    add_game(store, 11, "2026-01-20T23:00", "NYR", "MTL", state="FUT", fetched_at=LATE)

    with pytest.raises(HockeyModelError, match="game 11"):
        export(store, tmp_path, mode="strict", as_of=AS_OF)


def test_a_fit_saved_after_as_of_is_refused(store: sqlite3.Connection, tmp_path: Path) -> None:
    seed_forecast(store, IN_TIME)

    with pytest.raises(HockeyModelError, match="saved after as_of"):
        export(store, tmp_path, mode="strict", as_of=utc("2026-01-12T12:00"))


def test_a_recent_row_that_arrives_late_is_not_a_backfill(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store, IN_TIME)
    add_game(store, 6, "2026-01-19T23:00", "NYR", "MTL", fetched_at=LATE)
    add_team_form(store, 6, "NYR", 1.0, 1.0, fetched_at=LATE)

    assert replay_forecast(export(store, tmp_path, mode="strict", as_of=AS_OF)).match
