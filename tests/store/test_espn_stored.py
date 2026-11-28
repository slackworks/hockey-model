"""What the store holds of the ESPN event feeds answers a refresh without a request (#35)."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from refresh_support import fixture

from hockey_model.sources.espn_events import EVENTS_PARSER
from hockey_model.store.archive import OK, SHAPE_ERROR, Fetch, record_observation
from hockey_model.store.db import connect
from hockey_model.store.espn_stored import prior_event_id, stored_board
from hockey_model.store.source_reads import ESPN_EVENTS, ESPN_SUMMARY

NOW = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
DAY_URL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard?dates=20260110"
SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/summary?event="


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _summary_read(conn: sqlite3.Connection, url: str, when: datetime, status: str = OK) -> None:
    record_observation(conn, Fetch(ESPN_SUMMARY, url, when, status, "espn_summary:1", "7", b"{}"))


def _board_read(
    conn: sqlite3.Connection, body: bytes | None, when: datetime = NOW, status: str = OK
) -> None:
    record_observation(conn, Fetch(ESPN_EVENTS, DAY_URL, when, status, EVENTS_PARSER, None, body))


def test_a_game_with_no_summary_read_has_no_prior_event(conn: sqlite3.Connection) -> None:
    assert prior_event_id(conn, 7) is None


@pytest.mark.parametrize("status", [OK, "http_error", "store_error"])
def test_the_newest_summary_read_names_the_event_when_it_was_not_refused(
    conn: sqlite3.Connection, status: str
) -> None:
    _summary_read(conn, f"{SUMMARY}111", NOW)
    _summary_read(conn, f"{SUMMARY}222", NOW + timedelta(hours=1), status)
    assert prior_event_id(conn, 7) == "222"


def test_a_refused_summary_read_does_not_pin_its_event(conn: sqlite3.Connection) -> None:
    _summary_read(conn, f"{SUMMARY}111", NOW)
    _summary_read(conn, f"{SUMMARY}222", NOW + timedelta(hours=1), SHAPE_ERROR)
    assert prior_event_id(conn, 7) is None


def test_a_good_read_after_a_refused_one_names_its_event_again(conn: sqlite3.Connection) -> None:
    _summary_read(conn, f"{SUMMARY}111", NOW, SHAPE_ERROR)
    _summary_read(conn, f"{SUMMARY}222", NOW + timedelta(hours=1))
    assert prior_event_id(conn, 7) == "222"


@pytest.mark.parametrize("url", ["https://example.test/summary", f"{SUMMARY}12ab", f"{SUMMARY}"])
def test_a_summary_url_with_no_valid_event_id_names_no_event(
    conn: sqlite3.Connection, url: str
) -> None:
    _summary_read(conn, url, NOW)
    assert prior_event_id(conn, 7) is None


def test_a_recent_good_scoreboard_read_gives_its_events(conn: sqlite3.Connection) -> None:
    _board_read(conn, fixture("espn/scoreboard_20261103.json"))
    events = stored_board(conn, DAY_URL, NOW - timedelta(hours=1))
    assert events is not None
    assert [event.event_id for event in events]


def test_a_scoreboard_read_before_the_cutoff_is_not_used(conn: sqlite3.Connection) -> None:
    _board_read(conn, fixture("espn/scoreboard_20261103.json"))
    assert stored_board(conn, DAY_URL, NOW + timedelta(seconds=1)) is None


def test_a_scoreboard_read_at_the_cutoff_is_used(conn: sqlite3.Connection) -> None:
    _board_read(conn, fixture("espn/scoreboard_20261103.json"))
    assert stored_board(conn, DAY_URL, NOW) is not None


def test_a_refused_scoreboard_read_is_not_used(conn: sqlite3.Connection) -> None:
    _board_read(conn, b"{}", status=SHAPE_ERROR)
    assert stored_board(conn, DAY_URL, NOW - timedelta(hours=1)) is None


def test_the_newest_good_scoreboard_read_wins(conn: sqlite3.Connection) -> None:
    empty = json.dumps({"events": []}).encode()
    _board_read(conn, fixture("espn/scoreboard_20261103.json"), NOW)
    _board_read(conn, empty, NOW + timedelta(hours=1))
    assert stored_board(conn, DAY_URL, NOW - timedelta(hours=1)) == []


def test_a_stored_body_that_the_archive_cannot_return_gives_none(
    conn: sqlite3.Connection,
) -> None:
    _board_read(conn, fixture("espn/scoreboard_20261103.json"))
    conn.execute("UPDATE payloads SET body = x'00'")
    assert stored_board(conn, DAY_URL, NOW - timedelta(hours=1)) is None


def test_a_stored_read_whose_payload_row_is_gone_gives_none(conn: sqlite3.Connection) -> None:
    _board_read(conn, fixture("espn/scoreboard_20261103.json"))
    conn.commit()  # the pragma has no effect inside a transaction
    conn.execute("PRAGMA foreign_keys = OFF")  # a store file damaged outside this code
    conn.execute("DELETE FROM payloads")
    assert stored_board(conn, DAY_URL, NOW - timedelta(hours=1)) is None


@pytest.mark.parametrize("body", [b"{}", b"not json", None])
def test_a_stored_scoreboard_that_does_not_parse_gives_none(
    conn: sqlite3.Connection, body: bytes | None
) -> None:
    _board_read(conn, body)
    assert stored_board(conn, DAY_URL, NOW - timedelta(hours=1)) is None
