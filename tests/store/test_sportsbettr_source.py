"""The reader of a sportsbettr store opens it read-only and survives a damaged or hostile file."""

import sqlite3
from pathlib import Path
from typing import cast

import pytest
from sportsbettr_support import FETCH_COLUMNS, GAME, PLAY_COLUMNS, STAMP, make_source, saved_plays

from hockey_model.store.db import StoreError
from hockey_model.store.sportsbettr_source import LAST_SECOND, SourceGame, fetch_time, read_source

OTHER = "2025020710"


def _games(path: Path) -> dict[str, SourceGame]:
    return {game.game_id: game for game in read_source(path)}


def _damage(path: Path, sql: str, *params: object) -> None:
    store = sqlite3.connect(path)
    store.execute(sql, params)
    store.commit()
    store.close()


@pytest.mark.parametrize(
    "value",
    [1, STAMP, LAST_SECOND - 1],
)
def test_a_second_count_inside_the_range_is_a_utc_time(value: int) -> None:
    moment = fetch_time(value)
    assert moment is not None
    assert moment.utcoffset() is not None
    assert int(moment.timestamp()) == value


@pytest.mark.parametrize("value", [0, -1, LAST_SECOND, 10**13, True, 1.5, "1792960343", None, b"1"])
def test_a_value_that_is_not_a_valid_second_count_is_no_time(value: object) -> None:
    assert fetch_time(value) is None


def test_the_games_come_with_their_plays_in_sort_order(tmp_path: Path) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(8))})
    game = _games(path)[GAME]
    assert game.fault is None
    assert game.source_time == str(STAMP)
    assert game.play_count == 8
    orders = [play["sortOrder"] for play in cast("tuple[dict, ...]", game.plays)]
    assert orders == sorted(orders)


def test_a_play_that_is_not_json_names_the_game_and_the_next_game_still_reads(
    tmp_path: Path,
) -> None:
    path = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays(3)), OTHER: (STAMP + 1, None, saved_plays(3))},
    )
    _damage(path, "UPDATE nhl_plays SET raw_json = ? WHERE game_id = ?", "{not json", GAME)
    games = _games(path)
    assert games[GAME].fault == "a play is not valid JSON that the import can read"
    assert games[GAME].plays == ()
    assert games[OTHER].fault is None
    assert len(games[OTHER].plays) == 3


@pytest.mark.parametrize("raw", ["[" * 200_000, "1" * 5000, "\u0000"])
def test_a_play_that_the_json_reader_cannot_take_is_a_fault_of_that_game(
    tmp_path: Path, raw: str
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    _damage(path, "UPDATE nhl_plays SET raw_json = ?", raw)
    assert _games(path)[GAME].fault is not None


def test_a_play_that_is_bytes_that_are_not_text_is_a_fault_of_that_game(tmp_path: Path) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    _damage(path, "UPDATE nhl_plays SET raw_json = ?", b"\xff\xfe")
    assert _games(path)[GAME].fault is not None


def test_a_play_with_no_value_is_a_fault_of_that_game(tmp_path: Path) -> None:
    loose = PLAY_COLUMNS.replace("raw_json TEXT NOT NULL", "raw_json TEXT")
    path = make_source(
        tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))}, play_columns=loose
    )
    first = saved_plays(3)[0]["eventId"]
    _damage(path, "UPDATE nhl_plays SET raw_json = NULL WHERE event_id = ?", first)
    assert "holds NoneType, not JSON text" in str(_games(path)[GAME].fault)


def test_a_marker_that_is_no_time_keeps_the_text_that_the_source_wrote(tmp_path: Path) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: ("soon", None, saved_plays(3))})
    game = _games(path)[GAME]
    assert (game.fetched_at, game.source_time) == (None, "soon")


def test_a_game_with_plays_and_no_marker_comes_last_with_no_plays_and_no_time(
    tmp_path: Path,
) -> None:
    path = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays(3))},
        orphans={OTHER: (None, None, saved_plays(3))},
    )
    games = list(read_source(path))
    assert [game.game_id for game in games] == [GAME, OTHER]
    assert (games[1].fetched_at, games[1].source_time, games[1].plays) == (None, None, ())


def test_a_marker_with_no_game_id_does_not_hide_the_games_with_no_marker(tmp_path: Path) -> None:
    loose = "game_id TEXT, fetched_ts INTEGER, play_count INTEGER"
    path = make_source(
        tmp_path / "cache.db",
        {GAME: (STAMP, None, saved_plays(3))},
        orphans={OTHER: (None, None, saved_plays(3))},
        fetch_columns=loose,
    )
    _damage(path, "INSERT INTO nhl_play_fetches VALUES (NULL, 5, 5)")
    assert OTHER in _games(path)


def test_a_missing_file_is_a_named_error(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="there is no file at"):
        next(read_source(tmp_path / "none.db"))


def test_a_file_that_is_not_a_sqlite_database_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "text.db"
    path.write_text("this is not a database " * 100)
    with pytest.raises(StoreError, match="not a readable SQLite database"):
        next(read_source(path))


def test_a_source_without_the_play_tables_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    sqlite3.connect(path).close()
    with pytest.raises(StoreError, match="no table nhl_plays, nhl_play_fetches"):
        next(read_source(path))


def test_a_table_without_a_column_that_the_import_reads_is_a_named_error(tmp_path: Path) -> None:
    short = PLAY_COLUMNS.replace(" sort_order INTEGER,", "")
    path = make_source(tmp_path / "cache.db", {}, play_columns=short)
    with pytest.raises(StoreError, match="table nhl_plays has no column sort_order"):
        next(read_source(path))


def test_a_virtual_table_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "virtual.db"
    store = sqlite3.connect(path)
    try:
        store.execute(
            "CREATE VIRTUAL TABLE nhl_plays USING fts5(game_id, event_id, sort_order, raw_json)"
        )
    except sqlite3.OperationalError:
        pytest.skip("this SQLite has no fts5")
    store.execute(f"CREATE TABLE nhl_play_fetches ({FETCH_COLUMNS})")
    store.commit()
    store.close()
    with pytest.raises(StoreError, match="virtual or has generated columns"):
        next(read_source(path))


def test_a_table_with_a_generated_column_is_refused(tmp_path: Path) -> None:
    generated = PLAY_COLUMNS.replace(
        "PRIMARY KEY (game_id, event_id)",
        "twice INTEGER GENERATED ALWAYS AS (event_id * 2) STORED, PRIMARY KEY (game_id, event_id)",
    )
    path = make_source(tmp_path / "cache.db", {}, play_columns=generated)
    with pytest.raises(StoreError, match="virtual or has generated columns"):
        next(read_source(path))


def test_a_store_with_a_write_ahead_log_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "wal.db"
    store = sqlite3.connect(path)
    store.execute("PRAGMA journal_mode = WAL")
    store.execute("PRAGMA wal_autocheckpoint = 0")
    store.execute(f"CREATE TABLE nhl_plays ({PLAY_COLUMNS})")
    store.execute(f"CREATE TABLE nhl_play_fetches ({FETCH_COLUMNS})")
    store.commit()
    try:
        with pytest.raises(StoreError, match="write-ahead log"):
            next(read_source(path))
    finally:
        store.close()


def test_a_read_leaves_the_directory_of_the_source_as_it_was(tmp_path: Path) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    before = sorted(entry.name for entry in tmp_path.iterdir())
    list(read_source(path))
    assert sorted(entry.name for entry in tmp_path.iterdir()) == before


@pytest.mark.parametrize("suffix", ["-journal", "-wal"])
def test_a_source_with_a_journal_file_that_holds_bytes_is_refused(
    tmp_path: Path, suffix: str
) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    Path(f"{path}{suffix}").write_bytes(b"left by a crash")
    with pytest.raises(
        StoreError, match="stop the refresh of sportsbettr, or make a copy with `sqlite3"
    ):
        next(read_source(path))


def test_an_empty_journal_file_does_not_stop_the_read(tmp_path: Path) -> None:
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    Path(f"{path}-journal").write_bytes(b"")
    assert GAME in _games(path)


def test_the_advice_of_a_refusal_leads_to_a_source_that_is_not_refused(tmp_path: Path) -> None:
    """A copy that SQLite makes with .backup is one file, and the import reads it."""
    path = make_source(tmp_path / "cache.db", {GAME: (STAMP, None, saved_plays(3))})
    copy = tmp_path / "copy.db"
    source = sqlite3.connect(path)
    target = sqlite3.connect(copy)
    source.backup(target)
    target.close()
    source.close()
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["cache.db", "copy.db"]
    assert GAME in _games(copy)
