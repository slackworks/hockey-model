"""The import of the plays that a sportsbettr store kept (#35, sportsbettr#1455)."""

import argparse
import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from events_support import GAME as GAME_ID
from events_support import START, reconciled_game
from refresh_support import NOW, FakeClient, fixture
from seeding import add_game
from sportsbettr_support import GAME, STAMP, make_source, saved_plays

from hockey_model.forecast.snapshot import SNAPSHOT_TABLES
from hockey_model.reconcile import check_game_state, check_goals_by_team
from hockey_model.sources.nhl_events import PBP_PARSER, pbp_url
from hockey_model.sources.nhl_shifts import shifts_url
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER
from hockey_model.store import sportsbettr_import as import_module
from hockey_model.store.archive import (
    SHAPE_ERROR,
    Fetch,
    observations_for,
    observations_for_source,
    record_observation,
)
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
from hockey_model.store.sportsbettr_import import import_games
from hockey_model.store.sportsbettr_source import SourceGame, read_source
from hockey_model.store.stint_build import missing_inputs
from hockey_model.store_cli import run_store_command

IMPORTED = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _game(plays: list[dict], when: datetime | None, game_id: str = GAME) -> SourceGame:
    return SourceGame(game_id, when, "source", len(plays), tuple(plays))


def _observations(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT o.obs_id, o.fetched_at, o.status, o.parser, o.key, i.imported_at,"
        " i.source_time FROM observations o JOIN observation_imports i USING (obs_id)"
        " ORDER BY o.obs_id"
    ).fetchall()


def test_an_import_keeps_the_source_time_and_records_the_import_time_apart(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.games, report.imported, report.skipped) == (1, 1, 0)
    ((obs_id, fetched, status, parser, key, imported_at, source_time),) = _observations(conn)
    assert fetched == datetime.fromtimestamp(STAMP, UTC).isoformat(timespec="microseconds")
    assert (status, parser, key) == ("ok", IMPORT_PARSER, GAME)
    assert imported_at == IMPORTED.isoformat(timespec="microseconds")
    assert source_time == str(STAMP)
    assert conn.execute(
        "SELECT source FROM observations WHERE obs_id = ?", (obs_id,)
    ).fetchone() == (NHL_PBP,)


def test_the_rows_of_an_import_hold_no_team_no_direction_and_no_roster(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    import_games(conn, read_source(path), IMPORTED)
    rows = conn.execute(
        "SELECT COUNT(*), COUNT(owner_team), COUNT(attack_x_sign), MIN(game_state), MAX(game_state)"
        " FROM pbp_events"
    ).fetchone()
    assert rows == (len(saved_plays()), 0, 0, "UNKNOWN", "UNKNOWN")
    assert conn.execute("SELECT COUNT(*) FROM pbp_roster").fetchone() == (0,)


def test_an_import_writes_no_table_that_a_strict_forecast_reads(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    # An import stamps its rows with the fetch time of the source, so a strict export would take
    # them as rows that this store held then (#36).
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    report = import_games(conn, read_source(path), IMPORTED)

    assert report.imported == 1
    for table in SNAPSHOT_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,), table


def test_a_second_import_of_the_same_store_adds_nothing(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    import_games(conn, read_source(path), IMPORTED)
    again = import_games(conn, read_source(path), IMPORTED + timedelta(days=1))
    assert (again.imported, again.already_imported) == (0, 1)
    assert len(_observations(conn)) == 1
    assert conn.execute("SELECT COUNT(*) FROM pbp_events").fetchone() == (len(saved_plays()),)


def test_a_game_with_plays_and_no_fetch_time_is_skipped_and_named(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays())},
        orphans={"2025020710": (None, None, saved_plays(5))},
    )
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.games, report.imported, report.skipped) == (2, 1, 1)
    assert "2025020710: the source holds no fetch marker" in report.notes[0]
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
def test_a_marker_that_is_not_a_valid_time_leaves_the_game_in_themake_source(
    tmp_path: Path, conn: sqlite3.Connection, stamp: object, reason: str
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (stamp, None, saved_plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert reason in report.notes[0]
    assert _observations(conn) == []


def test_a_marker_whose_count_differs_from_the_plays_is_skipped(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, 999, saved_plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert report.skipped == 1
    assert "recorded 999 plays and holds 5" in report.notes[0]


def test_a_game_id_that_is_not_ten_digits_is_skipped(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {"20250207": (STAMP, None, saved_plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert report.skipped == 1
    assert "not ten digits" in report.notes[0]


def test_a_marker_with_no_play_is_skipped(tmp_path: Path, conn: sqlite3.Connection) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, 0, [])})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert "holds no play" in report.notes[0]


def test_plays_that_the_parser_refuses_are_stored_as_a_refused_read_with_no_rows(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    bad = saved_plays(5)
    del bad[2]["periodDescriptor"]
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, bad)})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.refused) == (0, 1)
    ((_, _, status, *_),) = _observations(conn)
    assert status == "shape_error"
    assert conn.execute("SELECT COUNT(*) FROM pbp_events").fetchone() == (0,)


def test_the_import_reads_the_source_store_and_never_changes_it(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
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
        _game(saved_plays(5), newest),
        _game(saved_plays(6), oldest),
        _game(saved_plays(7), middle),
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
        import_games(conn, [_game(saved_plays(5), datetime(2026, 1, 10, 10, 0, 0))], IMPORTED)
    assert _observations(conn) == []


def test_a_rebuild_rewrites_the_rows_of_an_import_with_the_parser_of_the_import(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    import_games(conn, read_source(path), IMPORTED)
    before = conn.execute("SELECT * FROM pbp_events ORDER BY event_id").fetchall()
    report = rebuild_events(conn, NHL_PBP, PBP_PARSER)
    assert (report.games, report.derived, report.rejected) == (1, 1, 0)
    assert conn.execute("SELECT * FROM pbp_events ORDER BY event_id").fetchall() == before


def test_an_import_is_not_a_good_read_for_the_refresh(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
    import_games(conn, read_source(path), IMPORTED)
    run = RefreshRun(conn, FakeClient(), NOW + timedelta(days=1))
    assert games_missing_events(run, NHL_PBP) == [GAME_ID]


def test_the_store_command_imports_the_file_and_prints_the_report(tmp_path: Path) -> None:
    store = tmp_path / "store.db"
    connect(store).close()
    source = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays())})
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
    import_games(conn, [_game(saved_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    report = reconcile_games(conn, IMPORTED, [GAME_ID])
    expected = f"game {GAME}: the newest play-by-play has no roster; an import holds none, so"
    assert report.skipped[0].startswith(expected)
    assert len(report.skipped) == 1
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
    import_games(conn, [_game(saved_plays(), later)], later + timedelta(days=1))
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
    import_games(conn, [_game(saved_plays(5), datetime(2026, 1, 10, tzinfo=UTC))], IMPORTED)
    only = conn.execute("SELECT obs_id FROM latest_event_observations").fetchall()
    assert len(only) == 1
    assert conn.execute("SELECT COUNT(*) FROM latest_pbp_events").fetchone() == (5,)


def test_a_game_that_only_an_import_holds_is_not_due_for_a_revisit(
    conn: sqlite3.Connection,
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    import_games(conn, [_game(saved_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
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
    import_games(conn, [_game(saved_plays(), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    assert games_pending_reconcile(conn) == []


def test_a_fetch_time_after_the_import_is_skipped_and_named(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    future = int(IMPORTED.timestamp()) + 1
    path = make_source(tmp_path / "cache.db", {GAME: (future, None, saved_plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert "is after the time of the import" in report.skipped_games[0]
    assert _observations(conn) == []


def test_a_fetch_time_at_the_import_time_is_imported(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    path = make_source(
        tmp_path / "cache.db", {GAME: (int(IMPORTED.timestamp()), None, saved_plays(5))}
    )
    assert import_games(conn, read_source(path), IMPORTED).imported == 1


def test_a_refused_game_is_named_with_its_error_and_a_rerun_names_it_again(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    bad = saved_plays(5)
    del bad[2]["periodDescriptor"]
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, bad)})
    first = import_games(conn, read_source(path), IMPORTED)
    again = import_games(conn, read_source(path), IMPORTED + timedelta(days=1))
    assert first.refused_games == again.refused_games
    assert first.refused_games[0].startswith(f"{GAME}: ")
    assert "periodDescriptor" in first.refused_games[0]
    assert (again.refused, again.imported, again.already_imported) == (1, 0, 0)
    assert len(_observations(conn)) == 1
    assert any("rejects" in note for note in again.notes)


def test_a_game_with_a_damaged_play_is_skipped_and_the_games_after_it_still_import(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    other = "2025020710"
    path = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays(5)), other: (STAMP + 1, None, saved_plays(5))},
    )
    damage = sqlite3.connect(path)
    damage.execute("UPDATE nhl_plays SET raw_json = '{' WHERE game_id = ?", (GAME,))
    damage.commit()
    damage.close()
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (1, 1)
    assert report.skipped_games[0].startswith(f"{GAME}: a play is not valid JSON")


def test_a_second_import_after_a_parser_change_stores_the_game_again(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(5))})
    import_games(conn, read_source(path), IMPORTED)
    monkeypatch.setattr(import_module, "IMPORT_PARSER", "sportsbettr_plays:2")
    report = import_games(conn, read_source(path), IMPORTED + timedelta(days=1))
    assert (report.imported, report.already_imported) == (1, 0)
    assert len(_observations(conn)) == 2


def test_plays_over_the_size_of_one_read_are_skipped_and_named(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(import_module, "MAX_BODY_BYTES", 100)
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(5))})
    report = import_games(conn, read_source(path), IMPORTED)
    assert (report.imported, report.skipped) == (0, 1)
    assert "over the 100 of one read" in report.skipped_games[0]


def test_a_write_fault_names_the_game_and_leaves_no_partial_rows(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> int:
        raise sqlite3.IntegrityError("disk is full")

    monkeypatch.setattr(import_module, "record_observation", broken)
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(5))})
    with pytest.raises(StoreError, match=f"import game {GAME}: cannot write the observation"):
        import_games(conn, read_source(path), IMPORTED)
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone() == (0,)


def test_the_store_command_exits_with_1_when_a_game_stays_in_the_source(tmp_path: Path) -> None:
    store = tmp_path / "store.db"
    connect(store).close()
    source = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays(5))},
        orphans={"2025020710": (None, None, saved_plays(5))},
    )
    args = argparse.Namespace(
        command="store", store_command="import-sportsbettr", db=str(store), source_path=str(source)
    )
    payload, code = run_store_command(args)
    assert code == 1
    assert isinstance(payload, dict)
    assert payload["skipped_games"] == ("2025020710: the source holds no fetch marker",)


def test_the_rows_of_an_import_name_the_parser_of_the_import_and_native_rows_do_not(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    import_games(
        conn,
        [_game(saved_plays(5), datetime(2026, 1, 12, tzinfo=UTC), "2025020710")],
        IMPORTED,
    )
    found = dict(conn.execute("SELECT game_id, MIN(parser) FROM pbp_events GROUP BY game_id"))
    assert found == {int(GAME): PBP_PARSER, 2025020710: IMPORT_PARSER}


def test_store_reconcile_does_not_list_a_game_that_only_an_import_holds(
    conn: sqlite3.Connection,
) -> None:
    import_games(conn, [_game(saved_plays(5), datetime(2026, 1, 11, tzinfo=UTC))], IMPORTED)
    report = reconcile_games(conn, IMPORTED)
    assert (report.skipped, report.failed, report.reconciled) == ((), (), 0)


def test_an_unknown_owner_and_an_unknown_state_fail_their_checks_and_never_pass() -> None:
    assert not check_goals_by_team({None: 3}, "EDM", "LAK", (3, 0), "REG").passed
    assert not check_game_state({"UNKNOWN"}).passed


def test_the_archive_lists_observations_by_fetch_time_and_not_by_insert_order(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    old = datetime(2025, 12, 1, tzinfo=UTC)
    import_games(conn, [_game(saved_plays(5), old)], IMPORTED)
    for found in (
        observations_for(conn, NHL_PBP, GAME),
        [o for o in observations_for_source(conn, NHL_PBP)],
    ):
        assert [o.parser for o in found] == [IMPORT_PARSER, PBP_PARSER]
        assert found[0].obs_id > found[1].obs_id


def test_a_rebuild_reads_an_import_whose_stored_parser_is_an_older_version(
    conn: sqlite3.Connection,
) -> None:
    """A bump of the import parser leaves the stored version as it was, and the rebuild copes."""
    reconciled_game(conn)
    import_games(
        conn, [_game(saved_plays(5), datetime(2026, 1, 12, tzinfo=UTC), "2025020710")], IMPORTED
    )
    conn.execute("UPDATE observations SET parser = 'sportsbettr_plays:0' WHERE key = '2025020710'")
    before = conn.execute("SELECT * FROM pbp_events ORDER BY obs_id, event_id").fetchall()
    report = rebuild_events(conn, NHL_PBP, PBP_PARSER)
    assert (report.games, report.derived, report.rejected) == (2, 2, 0)
    assert conn.execute("SELECT * FROM pbp_events ORDER BY obs_id, event_id").fetchall() == before


def test_a_native_read_that_the_parser_refused_hides_an_import_that_is_ok(
    conn: sqlite3.Connection,
) -> None:
    """The newest refusal wins, as it does for two native reads, so the game has no events."""
    import_games(conn, [_game(saved_plays(5), datetime(2026, 1, 12, tzinfo=UTC))], IMPORTED)
    refused = Fetch(
        NHL_PBP, pbp_url(GAME_ID), datetime(2026, 1, 1, tzinfo=UTC), SHAPE_ERROR, PBP_PARSER,
        GAME, b"{}",
    )  # fmt: skip
    obs_id = record_observation(conn, refused)
    latest = conn.execute("SELECT obs_id FROM latest_event_observations").fetchall()
    assert latest == [(obs_id,)]
    assert conn.execute("SELECT COUNT(*) FROM latest_pbp_events").fetchone() == (0,)


def test_the_roster_note_does_not_name_an_import_for_a_native_play_by_play(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    conn.execute("DELETE FROM pbp_roster")
    assert missing_inputs(conn, GAME_ID) == "the newest play-by-play has no roster"


def test_the_roster_note_names_an_import_when_the_play_by_play_is_one(
    conn: sqlite3.Connection,
) -> None:
    add_game(conn, GAME_ID, START, home="EDM", away="LAK", score=(3, 4))
    served: dict[str, bytes | Exception] = {
        shifts_url(GAME_ID): fixture("nhl/shifts_2025020709.json")
    }
    read_events(RefreshRun(conn, FakeClient(served), NOW), NHL_SHIFTS, [GAME_ID])
    import_games(conn, [_game(saved_plays(5), datetime(2026, 1, 12, tzinfo=UTC))], IMPORTED)
    assert missing_inputs(conn, GAME_ID).endswith("an import holds none, so read the game")
