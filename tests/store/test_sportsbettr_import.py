"""The import of the plays that a sportsbettr store kept (#35, sportsbettr#1455)."""

import argparse
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from events_support import GAME as GAME_ID
from events_support import START, reconciled_game
from refresh_support import NOW, FakeClient, fixture
from seeding import add_game

from hockey_model.sources.nhl_events import PBP_PARSER
from hockey_model.sources.nhl_shifts import shifts_url
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER
from hockey_model.store.boxscore_revisit import reads_due
from hockey_model.store.db import StoreError, connect
from hockey_model.store.event_rebuild import rebuild_events
from hockey_model.store.reconcile_game import reconcile_games
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_events import (
    games_missing_events,
    games_pending_reconcile,
    read_events,
)
from hockey_model.store.source_reads import NHL_PBP, NHL_SHIFTS
from hockey_model.store.sportsbettr_import import (
    ORIGIN,
    SourceGame,
    import_games,
    read_source,
)
from hockey_model.store_cli import run_store_command

GAME = "2025020709"
STAMP = 1_792_960_343
IMPORTED = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
SOURCE_DDL = (
    "CREATE TABLE nhl_plays (game_id TEXT NOT NULL, event_id INTEGER NOT NULL, period INTEGER,"
    " time_in_period TEXT, time_remaining TEXT, situation_code TEXT, type_desc_key TEXT,"
    " sort_order INTEGER, event_owner_team_id INTEGER, x_coord INTEGER, y_coord INTEGER,"
    " zone_code TEXT, shooting_player_id INTEGER, blocking_player_id INTEGER,"
    " goalie_in_net_id INTEGER, raw_json TEXT NOT NULL, PRIMARY KEY (game_id, event_id))",
    "CREATE TABLE nhl_play_fetches (game_id TEXT PRIMARY KEY, fetched_ts INTEGER NOT NULL,"
    " play_count INTEGER NOT NULL)",
)


def _plays(count: int | None = None) -> list[dict]:
    plays = json.loads(fixture("nhl/pbp_2025020709.json"))["plays"]
    return plays if count is None else plays[:count]


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _source(
    path: Path, games: dict[str, tuple[object, int | None, list[dict]]], orphans: dict | None = None
) -> Path:
    """Write a sportsbettr store: ``game -> (fetched_ts, play_count, plays)``."""
    store = sqlite3.connect(path)
    for ddl in SOURCE_DDL:
        store.execute(ddl)
    for game_id, (stamp, count, plays) in {**games, **(orphans or {})}.items():
        for play in plays:
            store.execute(
                "INSERT INTO nhl_plays (game_id, event_id, sort_order, raw_json) VALUES (?,?,?,?)",
                (game_id, play["eventId"], play["sortOrder"], json.dumps(play)),
            )
        if game_id in games:
            store.execute(
                "INSERT INTO nhl_play_fetches VALUES (?,?,?)",
                (game_id, stamp, len(plays) if count is None else count),
            )
    store.commit()
    store.close()
    return path


def _game(plays: list[dict], when: datetime | None, game_id: str = GAME) -> SourceGame:
    return SourceGame(game_id, when, "source", len(plays), tuple(plays))


def _observations(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT o.obs_id, o.fetched_at, o.status, o.parser, o.key, i.imported_at, i.origin,"
        " i.source_time FROM observations o JOIN observation_imports i USING (obs_id)"
        " ORDER BY o.obs_id"
    ).fetchall()


def test_an_import_keeps_the_source_time_and_records_the_import_time_apart(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.games, report.imported, report.skipped) == (1, 1, 0)
    ((obs_id, fetched, status, parser, key, imported_at, origin, source_time),) = _observations(
        conn
    )
    assert fetched == datetime.fromtimestamp(STAMP, UTC).isoformat(timespec="microseconds")
    assert (status, parser, key) == ("ok", IMPORT_PARSER, GAME)
    assert imported_at == IMPORTED.isoformat(timespec="microseconds")
    assert (origin, source_time) == (ORIGIN, str(STAMP))
    assert conn.execute(
        "SELECT source FROM observations WHERE obs_id = ?", (obs_id,)
    ).fetchone() == (NHL_PBP,)


def test_the_rows_of_an_import_hold_no_team_no_direction_and_no_roster(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    import_games(conn, read_source(path), IMPORTED)
    rows = conn.execute(
        "SELECT COUNT(*), COUNT(owner_team), COUNT(attack_x_sign), MIN(game_state), MAX(game_state)"
        " FROM pbp_events"
    ).fetchone()
    assert rows == (len(_plays()), 0, 0, "UNKNOWN", "UNKNOWN")
    assert conn.execute("SELECT COUNT(*) FROM pbp_roster").fetchone() == (0,)


def test_a_second_import_of_the_same_store_adds_nothing(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    import_games(conn, read_source(path), IMPORTED)
    again = import_games(conn, read_source(path), IMPORTED + timedelta(days=1))
    assert (again.imported, again.already_imported) == (0, 1)
    assert len(_observations(conn)) == 1
    assert conn.execute("SELECT COUNT(*) FROM pbp_events").fetchone() == (len(_plays()),)


def test_a_game_with_plays_and_no_fetch_time_is_skipped_and_named(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, _plays())},
        orphans={"2025020710": (None, None, _plays(5))},
    )
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.games, report.imported, report.skipped) == (2, 1, 1)
    assert "2025020710: the source holds no valid fetch time" in report.notes[0]
    assert conn.execute(
        "SELECT COUNT(*) FROM observations WHERE key = '2025020710'"
    ).fetchone() == (0,)


@pytest.mark.parametrize(
    ("stamp", "reason"),
    [
        (0, "no valid fetch time"),
        (-5, "no valid fetch time"),
        (10**12, "no valid fetch time"),
        ("soon", "no valid fetch time"),
    ],
)
def test_a_marker_that_is_not_a_valid_time_leaves_the_game_in_the_source(
    tmp_path: Path, conn: sqlite3.Connection, stamp: object, reason: str
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (stamp, None, _plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert reason in report.notes[0]
    assert _observations(conn) == []


def test_a_marker_whose_count_differs_from_the_plays_is_skipped(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, 999, _plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert report.skipped == 1
    assert "recorded 999 plays and holds 5" in report.notes[0]


def test_a_game_id_that_is_not_ten_digits_is_skipped(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {"20250207": (STAMP, None, _plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert report.skipped == 1
    assert "not ten digits" in report.notes[0]


def test_a_marker_with_no_play_is_skipped(tmp_path: Path, conn: sqlite3.Connection) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, 0, [])})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert "holds no play" in report.notes[0]


def test_plays_that_the_parser_refuses_are_stored_as_a_refused_read_with_no_rows(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    bad = _plays(5)
    del bad[2]["periodDescriptor"]
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, bad)})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.refused) == (0, 1)
    ((_, _, status, *_),) = _observations(conn)
    assert status == "shape_error"
    assert conn.execute("SELECT COUNT(*) FROM pbp_events").fetchone() == (0,)


def test_the_import_reads_the_source_store_and_never_changes_it(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    import_games(conn, read_source(path), IMPORTED)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_a_missing_source_file_is_a_named_error(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="there is no file at"):
        next(read_source(tmp_path / "none.db"))


def test_a_source_without_the_play_tables_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    sqlite3.connect(path).close()
    with pytest.raises(StoreError, match="no table nhl_plays, nhl_play_fetches"):
        next(read_source(path))


def test_the_latest_view_picks_the_newest_real_time_whatever_its_offset_or_fraction(
    conn: sqlite3.Connection,
) -> None:
    """sportsbettr#1455: an old fetch inserted after a new one must not win as text."""
    far_east = timezone(timedelta(hours=14))
    far_west = timezone(timedelta(hours=-5))
    newest = datetime(2026, 1, 10, 10, 0, 0, tzinfo=far_west)
    middle = datetime(2026, 1, 10, 12, 0, 0, 250000, tzinfo=UTC)
    oldest = datetime(2026, 1, 10, 23, 0, 0, tzinfo=far_east)
    assert oldest < middle < newest
    versions = [
        _game(_plays(5), newest),
        _game(_plays(6), oldest),
        _game(_plays(7), middle),
    ]
    import_games(conn, versions, IMPORTED)
    latest = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT obs_id) FROM latest_pbp_events WHERE game_id = ?",
        (int(GAME),),
    ).fetchone()
    assert latest == (5, 1)


def test_a_time_with_no_timezone_is_an_error_that_names_the_game(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(StoreError, match=f"import game {GAME}: source time 'source' has no tim"):
        import_games(conn, [_game(_plays(5), datetime(2026, 1, 10, 10, 0, 0))], IMPORTED)
    assert _observations(conn) == []


def test_a_rebuild_rewrites_the_rows_of_an_import_with_the_parser_of_the_import(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    import_games(conn, read_source(path), IMPORTED)
    before = conn.execute("SELECT * FROM pbp_events ORDER BY event_id").fetchall()
    report = rebuild_events(conn, NHL_PBP, PBP_PARSER)
    assert (report.games, report.derived, report.rejected) == (1, 1, 0)
    assert conn.execute("SELECT * FROM pbp_events ORDER BY event_id").fetchall() == before


def test_an_import_is_not_a_good_read_for_the_refresh(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    path = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    import_games(conn, read_source(path), IMPORTED)
    run = RefreshRun(conn, FakeClient(), NOW + timedelta(days=1))
    assert games_missing_events(run, NHL_PBP) == [GAME_ID]


def test_the_store_command_imports_the_file_and_prints_the_report(tmp_path: Path) -> None:
    store = tmp_path / "store.db"
    connect(store).close()
    source = _source(tmp_path / "cache.db", {GAME: (STAMP, None, _plays())})
    args = argparse.Namespace(
        command="store",
        store_command="import-sportsbettr",
        db=str(store),
        source_path=str(source),
    )
    payload, code = run_store_command(args)
    assert code == 0
    assert isinstance(payload, dict)
    assert (payload["games"], payload["imported"], payload["skipped"]) == (1, 1, 0)
    assert payload["path"] == str(source)


def test_the_store_command_names_a_missing_store_file(tmp_path: Path) -> None:
    args = argparse.Namespace(
        command="store",
        store_command="import-sportsbettr",
        db=str(tmp_path / "none.db"),
        source_path=str(tmp_path / "cache.db"),
    )
    with pytest.raises(StoreError, match="no store file"):
        run_store_command(args)


def test_a_game_with_imported_plays_gets_no_stints_and_a_note_that_names_the_roster(
    conn: sqlite3.Connection,
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    served: dict[str, bytes | Exception] = {
        shifts_url(GAME_ID): fixture("nhl/shifts_2025020709.json")
    }
    run = RefreshRun(conn, FakeClient(served), NOW + timedelta(days=20))
    read_events(run, NHL_SHIFTS, [GAME_ID])
    import_games(conn, [_game(_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    report = reconcile_games(conn, IMPORTED, [GAME_ID])
    assert report.skipped == (f"game {GAME}: the newest play-by-play has no roster",)
    assert conn.execute("SELECT COUNT(*) FROM stints").fetchone() == (0,)
    assert conn.execute("SELECT COUNT(*) FROM event_status").fetchone() == (0,)


def test_an_import_with_a_newer_time_does_not_hide_a_native_read(
    conn: sqlite3.Connection,
) -> None:
    """A native read holds the roster, so the stints of its game must survive a later import."""
    reconciled_game(conn)
    native = conn.execute(
        "SELECT obs_id FROM observations WHERE source = ? AND key = ?", (NHL_PBP, GAME)
    ).fetchone()[0]
    assert reconcile_games(conn, IMPORTED, [GAME_ID]).reconciled == 1
    later = datetime(2026, 6, 1, tzinfo=UTC)
    import_games(conn, [_game(_plays(), later)], later + timedelta(days=1))
    latest = conn.execute(
        "SELECT obs_id FROM latest_event_observations WHERE obs_id IN"
        " (SELECT obs_id FROM observations WHERE source = ?)",
        (NHL_PBP,),
    )
    assert latest.fetchall() == [(native,)]
    report = reconcile_games(conn, IMPORTED, [GAME_ID])
    assert (report.reconciled, report.skipped) == (1, ())
    assert conn.execute("SELECT COUNT(*) FROM stints").fetchone()[0] > 0


def test_an_import_is_the_latest_read_only_when_no_native_read_exists(
    conn: sqlite3.Connection,
) -> None:
    import_games(conn, [_game(_plays(5), datetime(2026, 1, 10, tzinfo=UTC))], IMPORTED)
    only = conn.execute("SELECT obs_id FROM latest_event_observations").fetchall()
    assert len(only) == 1
    assert conn.execute("SELECT COUNT(*) FROM latest_pbp_events").fetchone() == (5,)


def test_a_game_that_only_an_import_holds_is_not_due_for_a_revisit(
    conn: sqlite3.Connection,
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    import_games(conn, [_game(_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    now = datetime(2026, 3, 1, tzinfo=UTC)
    assert reads_due(conn, now, (2, 14), NHL_PBP) == []


def test_a_game_with_an_imported_play_by_play_is_not_pending_reconcile(
    conn: sqlite3.Connection,
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    served: dict[str, bytes | Exception] = {
        shifts_url(GAME_ID): fixture("nhl/shifts_2025020709.json")
    }
    read_events(RefreshRun(conn, FakeClient(served), NOW), NHL_SHIFTS, [GAME_ID])
    import_games(conn, [_game(_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    assert games_pending_reconcile(conn) == []
