"""Tests for schema version 13: the table of imported observations (#35)."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from seeding import add_game, drop_import_tables, drop_stint_tables

from hockey_model.store.archive import OK, Fetch, record_observation
from hockey_model.store.db import SCHEMA_VERSION, connect
from hockey_model.store.source_reads import NHL_PBP
from hockey_model.store.upgrade import upgrade_store

WHEN = datetime(2026, 1, 11, 6, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _obs(conn: sqlite3.Connection) -> int:
    fetch = Fetch(NHL_PBP, "https://example.test/u", WHEN, OK, "nhl_pbp:1", "2025020709", b"{}")
    return record_observation(conn, fetch)


def test_the_schema_has_the_import_table_since_version_thirteen() -> None:
    assert SCHEMA_VERSION >= 13


def test_the_upgrade_from_version_twelve_adds_an_empty_table_and_keeps_every_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v12.db"
    store = connect(path)
    add_game(store, 7, "2026-01-05T00:00:00+00:00")
    drop_import_tables(store)
    store.execute("UPDATE schema_version SET version = 12")
    store.commit()
    store.close()
    report = upgrade_store(path)
    assert (report.from_version, report.to_version) == (12, SCHEMA_VERSION)
    upgraded = connect(path)
    try:
        assert upgraded.execute("SELECT COUNT(*) FROM observation_imports").fetchone() == (0,)
        assert upgraded.execute("SELECT COUNT(*) FROM games").fetchone() == (1,)
    finally:
        upgraded.close()


def test_the_upgrade_from_version_eleven_passes_through_the_import_step(tmp_path: Path) -> None:
    path = tmp_path / "v11.db"
    store = connect(path)
    drop_stint_tables(store)
    store.execute("UPDATE schema_version SET version = 11")
    store.commit()
    store.close()
    assert upgrade_store(path).from_version == 11
    upgraded = connect(path)
    try:
        assert upgraded.execute("SELECT COUNT(*) FROM observation_imports").fetchone() == (0,)
    finally:
        upgraded.close()


def test_an_import_row_names_one_observation_once(conn: sqlite3.Connection) -> None:
    obs = _obs(conn)
    insert = (
        "INSERT INTO observation_imports (obs_id, imported_at, origin, source_time)"
        " VALUES (?,?,?,?)"
    )
    conn.execute(insert, (obs, "2026-11-28T00:00:00.000000+00:00", "sportsbettr", "1792960343"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (obs, "2026-11-29T00:00:00.000000+00:00", "sportsbettr", "1"))


def test_an_import_row_needs_an_observation_that_exists(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO observation_imports (obs_id, imported_at, origin, source_time)"
            " VALUES (999, 'a', 'b', 'c')"
        )
