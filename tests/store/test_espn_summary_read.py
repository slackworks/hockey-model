"""Tests for the newest ESPN summary read of a stored game (#35)."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hockey_model.store.archive import OK, Fetch, record_observation
from hockey_model.store.db import StoreError, connect
from hockey_model.store.espn_summary_read import newest_summary
from hockey_model.store.source_reads import ESPN_SUMMARY

GAME = 2025020709
NOW = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _read(conn: sqlite3.Connection, when: datetime) -> None:
    record_observation(
        conn,
        Fetch(ESPN_SUMMARY, "https://example.test/e", when, OK, "espn_summary:1", str(GAME)),
    )


def test_a_summary_read_gives_its_time_and_status(conn: sqlite3.Connection) -> None:
    _read(conn, NOW)
    found = newest_summary(conn, GAME)
    assert found is not None
    assert (found.status, found.fetched_at) == (OK, NOW)


def test_the_newest_read_is_the_latest_one(conn: sqlite3.Connection) -> None:
    _read(conn, NOW)
    _read(conn, NOW + timedelta(hours=1))
    found = newest_summary(conn, GAME)
    assert found is not None
    assert found.fetched_at == NOW + timedelta(hours=1)


def test_a_game_with_no_summary_read_gives_none(conn: sqlite3.Connection) -> None:
    assert newest_summary(conn, GAME) is None


def test_a_stored_time_that_does_not_parse_is_a_store_error_that_names_the_game(
    conn: sqlite3.Connection,
) -> None:
    _read(conn, NOW)
    conn.execute(
        "UPDATE observations SET fetched_at = 'yesterday' WHERE source = ?", (ESPN_SUMMARY,)
    )
    with pytest.raises(StoreError, match=f"game {GAME}: the stored time 'yesterday'"):
        newest_summary(conn, GAME)
