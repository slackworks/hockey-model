"""Tests for the coverage report of the event dataset (#35)."""

import argparse
import sqlite3
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from events_support import GAME, START, reconciled_game
from hypothesis import given
from hypothesis import strategies as st
from refresh_support import NOW
from seeding import add_game

from hockey_model.reconcile_toi import (
    SHIFT_COUNT_TOLERANCE,
    STRENGTH_TOI_TOLERANCE_S,
    TOI_TOLERANCE_S,
    EspnStrength,
    StintStrength,
    merged_shift_counts,
    stint_strengths,
)
from hockey_model.sources.espn_summary import EspnSkaterToi, EspnSummary
from hockey_model.stints import GOALIE
from hockey_model.store.archive import OK, Fetch, record_observation
from hockey_model.store.db import StoreError, connect
from hockey_model.store.event_coverage import coverage, percentile, spread, strength_differences
from hockey_model.store.event_writes import write_espn
from hockey_model.store.source_reads import ESPN_SUMMARY
from hockey_model.store.stint_build import build_game_stints, game_inputs
from hockey_model.store_cli import run_store_command

SEASON = "20252026"


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _season(conn: sqlite3.Connection) -> dict:
    report = coverage(conn)
    seasons = report["seasons"]
    assert isinstance(seasons, dict)
    return seasons[SEASON]


def _totals(conn: sqlite3.Connection) -> dict[int, StintStrength]:
    """Return the time on ice by strength that the stints of the game give."""
    inputs = game_inputs(conn, GAME)
    assert inputs is not None
    goalies = {player for player, position in inputs.positions.items() if position == GOALIE}
    built = build_game_stints(conn, GAME)
    assert built is not None
    shifts = merged_shift_counts(inputs.intervals, goalies)
    return stint_strengths(built.stints.stints, shifts)


def _mcdavid(conn: sqlite3.Connection) -> int:
    """Return the id of the EDM skater that the stored boxscore names C. McDavid."""
    found = conn.execute(
        "SELECT nhl_id FROM latest_players WHERE full_name = 'C. McDavid'"
    ).fetchone()
    assert found is not None
    return found[0]


def _espn(conn: sqlite3.Connection, **over: int) -> None:
    """Store an ESPN summary of one skater whose line is the stints, changed by ``over``."""
    mine = _totals(conn)[_mcdavid(conn)]
    values = {
        "toi": mine.es_seconds + mine.pp_seconds + mine.sh_seconds,
        "pp_toi": mine.pp_seconds,
        "sh_toi": mine.sh_seconds,
        "es_toi": mine.es_seconds,
        "shifts": mine.shifts,
    }
    values.update(over)
    fetch = Fetch(ESPN_SUMMARY, "https://example.test/e", NOW, OK, "espn_summary:1", str(GAME))
    obs = record_observation(conn, fetch)
    write_espn(conn, obs, GAME, EspnSummary((EspnSkaterToi("EDM", 1, "Connor McDavid", **values),)))


def test_percentile_takes_the_nearest_rank() -> None:
    values = list(range(1, 101))
    assert [percentile(values, p) for p in (1, 50, 95, 99, 100)] == [1, 50, 95, 99, 100]


def test_percentile_of_one_value_is_that_value() -> None:
    assert percentile([7], 99) == 7


@pytest.mark.parametrize("pct", [0, 101, -5])
def test_percentile_refuses_a_rank_outside_the_range(pct: int) -> None:
    with pytest.raises(ValueError, match="above 0 and at most 100"):
        percentile([1, 2], pct)


def test_percentile_refuses_no_value() -> None:
    with pytest.raises(ValueError, match="no value"):
        percentile([], 50)


@given(st.lists(st.integers(0, 600), min_size=1, max_size=200).map(sorted))
def test_percentiles_are_values_of_the_set_and_do_not_fall_as_the_rank_rises(
    values: list[int],
) -> None:
    ranks = [percentile(values, p) for p in (1, 25, 50, 75, 95, 99, 100)]
    assert all(r in values for r in ranks)
    assert ranks == sorted(ranks)
    assert ranks[-1] == values[-1]


def test_spread_counts_the_differences_over_the_tolerance() -> None:
    result = spread([0, 0, 0, 4, 5, 6, 9], 5)
    assert result == {"lines": 7, "median": 4, "p95": 9, "p99": 9, "largest": 9, "over": 2}


def test_spread_of_no_difference_has_no_percentile() -> None:
    assert spread([], 5) == {
        "lines": 0,
        "median": None,
        "p95": None,
        "p99": None,
        "largest": None,
        "over": 0,
    }


def test_strength_differences_skip_a_skater_with_no_stint_and_an_empty_strength() -> None:
    espn = [EspnStrength(1, 1200, 0, 0, 1200, 20), EspnStrength(2, 900, 0, 0, 900, 15)]
    stints = {1: StintStrength(1, pp_seconds=0, sh_seconds=0, es_seconds=1190, shifts=21)}
    by_strength, gaps = strength_differences(espn, stints)
    assert by_strength == {"ES": [10], "PP": [], "SH": []}
    assert gaps == Counter({1: 1})


def test_strength_differences_count_a_strength_that_only_one_side_shows() -> None:
    espn = [EspnStrength(1, 100, 30, 0, 70, 3)]
    stints = {1: StintStrength(1, pp_seconds=0, sh_seconds=12, es_seconds=70, shifts=3)}
    by_strength, _ = strength_differences(espn, stints)
    assert by_strength == {"ES": [0], "PP": [30], "SH": [12]}


def test_a_reconciled_game_counts_by_status_and_measures_the_shift_time(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    season = _season(conn)
    assert season["games"] == {"reconciled": 1, "provisional": 0, "incomplete": 0, "unread": 0}
    assert season["shift_toi"]["lines"] > 0
    assert season["shift_toi"]["over"] == 0
    assert season["shift_toi"]["largest"] <= 5
    assert season["shift_toi_refused"] == {}
    assert season["espn_games"] == 0


def test_a_final_game_with_no_event_read_is_unread(conn: sqlite3.Connection) -> None:
    add_game(conn, GAME + 1, START, home="EDM", away="LAK")
    season = _season(conn)
    assert season["games"] == {"reconciled": 0, "provisional": 0, "incomplete": 0, "unread": 1}
    assert season["shift_toi"]["lines"] == 0


def test_a_game_that_is_not_final_is_not_counted(conn: sqlite3.Connection) -> None:
    add_game(conn, GAME + 1, START, state="LIVE")
    assert coverage(conn)["seasons"] == {}


def test_a_game_with_no_boxscore_is_named_and_adds_no_line(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    conn.execute("DELETE FROM skater_game_revisions")
    conn.execute("DELETE FROM goalie_game_revisions")
    conn.execute("DELETE FROM boxscore_revisions")
    season = _season(conn)
    assert season["shift_toi"]["lines"] == 0
    assert season["shift_toi_refused"] == {"the game has no boxscore": 1}


def test_an_espn_skater_that_matches_the_stints_adds_exact_lines(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _espn(conn)
    season = _season(conn)
    assert season["espn_games"] == 1
    assert season["strength_toi"]["ES"]["lines"] == 1
    assert season["strength_toi"]["ES"]["largest"] == 0
    assert season["shift_count"] == {"rows": 1, "stints_minus_espn": {"0": 1}, "over": 0}


def test_an_espn_time_that_differs_is_over_the_tolerance(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    mine = _totals(conn)[_mcdavid(conn)]
    over = STRENGTH_TOI_TOLERANCE_S + 1
    _espn(conn, es_toi=mine.es_seconds + over, shifts=mine.shifts + 2)
    season = _season(conn)
    assert season["strength_toi"]["ES"]["over"] == 1
    assert season["strength_toi"]["ES"]["largest"] == over
    assert season["shift_count"]["over"] == 1
    assert season["shift_count"]["stints_minus_espn"] == {"-2": 1}


def test_the_total_adds_the_seasons_and_names_the_tolerances(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    add_game(conn, GAME + 1, START, season=20242025)
    add_game(conn, GAME + 2, START, season=20242025)
    report = coverage(conn)
    assert list(report["seasons"]) == ["20242025", "20252026"]
    assert report["all"]["games"] == {
        "reconciled": 1,
        "provisional": 0,
        "incomplete": 0,
        "unread": 2,
    }
    assert report["tolerances"] == {
        "toi_s": TOI_TOLERANCE_S,
        "strength_toi_s": STRENGTH_TOI_TOLERANCE_S,
        "shift_count": SHIFT_COUNT_TOLERANCE,
    }


def test_coverage_writes_nothing(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    conn.commit()
    changes = conn.total_changes
    coverage(conn)
    assert conn.total_changes == changes


def _args(db: Path) -> argparse.Namespace:
    return argparse.Namespace(command="store", store_command="coverage", db=str(db))


def test_the_command_prints_the_report_and_exits_zero(tmp_path: Path) -> None:
    path = tmp_path / "cli.db"
    store = connect(path)
    reconciled_game(store)
    store.commit()
    store.close()
    payload, code = run_store_command(_args(path))
    assert code == 0
    assert isinstance(payload, dict)
    assert payload["seasons"][SEASON]["games"]["reconciled"] == 1


def test_the_command_names_a_missing_store(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="no store file"):
        run_store_command(_args(tmp_path / "none.db"))
