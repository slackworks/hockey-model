"""Refresh reads the ESPN summary of final games and reconciles them (#35, #367)."""

import copy
import json
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from events_support import GAME, reconciled_game, status_rows
from refresh_support import NOW, FakeClient, fixture

from hockey_model.game_day import game_day_of
from hockey_model.sources.errors import SourceError
from hockey_model.sources.espn_events import scoreboard_url
from hockey_model.sources.espn_summary import SUMMARY_PARSER, summary_url
from hockey_model.sources.nhl import GameRow
from hockey_model.store.db import connect
from hockey_model.store.reads import game_row
from hockey_model.store.rebuild import rebuild_source
from hockey_model.store.refresh import refresh
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_espn import read_espn
from hockey_model.store.source_reads import ESPN_EVENTS, ESPN_SUMMARY, abandoned_urls

EVENT = "401803060"
LATER = NOW + timedelta(days=21)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _board(*, home: str = "EDM", away: str = "LA", event_id: str = EVENT) -> bytes:
    """The ESPN scoreboard of the day of the game: one event that fits stored game GAME."""
    payload = json.loads(fixture("espn/scoreboard_20261103.json"))
    event = copy.deepcopy(payload["events"][0])
    event["id"] = event_id
    event["date"] = "2026-01-10T01:00Z"
    for competitor in event["competitions"][0]["competitors"]:
        competitor["team"]["abbreviation"] = home if competitor["homeAway"] == "home" else away
    payload["events"] = [event]
    return json.dumps(payload).encode()


def _day_url(conn: sqlite3.Connection) -> str:
    game = game_row(conn, GAME)
    assert game is not None
    return scoreboard_url(game_day_of(game.start))


def _served(conn: sqlite3.Connection) -> dict[str, bytes | Exception]:
    return {
        _day_url(conn): _board(),
        summary_url(EVENT): fixture("espn/summary_401803060.json"),
    }


def _game(conn: sqlite3.Connection) -> GameRow:
    game = game_row(conn, GAME)
    assert game is not None
    return game


def _read(conn: sqlite3.Connection, served: dict[str, bytes | Exception]) -> RefreshRun:
    run = RefreshRun(conn, FakeClient(served), LATER)
    read_espn(run, [_game(conn)])
    return run


def _check(conn: sqlite3.Connection, name: str) -> dict:
    (notes,) = conn.execute("SELECT notes FROM event_status WHERE game_id = ?", (GAME,)).fetchone()
    return next(check for check in json.loads(notes) if check["check"] == name)


def test_the_summary_of_a_game_is_stored_under_the_game_and_checks_its_teams(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    assert _check(conn, "espn_teams")["detail"].get("skipped")
    run = _read(conn, _served(conn))
    assert run.errors == [] and run.notes == []
    assert conn.execute(
        "SELECT COUNT(DISTINCT obs_id) FROM espn_skater_toi WHERE game_id = ?", (GAME,)
    ).fetchone() == (1,)
    assert conn.execute(
        "SELECT key, status FROM observations WHERE source = ?", (ESPN_SUMMARY,)
    ).fetchall() == [(str(GAME), "ok")]
    assert conn.execute(
        "SELECT key, status FROM observations WHERE source = ?", (ESPN_EVENTS,)
    ).fetchall() == [(None, "ok")]
    assert not _check(conn, "espn_teams")["detail"].get("skipped")
    assert [row[0] for row in status_rows(conn)] == ["reconciled"]


def test_a_refused_summary_changes_the_stored_status(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    refused = json.loads(fixture("espn/summary_401803060.json"))
    refused["header"]["id"] = "999"
    run = _read(conn, _served(conn) | {summary_url(EVENT): json.dumps(refused).encode()})
    assert run.errors == []
    assert any(note.startswith("espn_summary: ") for note in run.notes)
    assert [row[0] for row in status_rows(conn)] == ["incomplete"]
    assert _check(conn, "espn_teams")["passed"] is False


def test_a_summary_with_the_wrong_teams_marks_the_game_incomplete(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    served = _served(conn) | {_day_url(conn): _board(home="BOS", away="NYR")}
    run = _read(conn, served)
    assert any("no ESPN event" in note for note in run.notes)
    assert [row[0] for row in status_rows(conn)] == ["reconciled"]


def test_a_day_with_no_event_for_the_game_is_a_note_and_no_failure(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    empty = json.loads(_board())
    empty["events"] = []
    client = FakeClient(_served(conn) | {_day_url(conn): json.dumps(empty).encode()})
    run = RefreshRun(conn, client, LATER)
    read_espn(run, [_game(conn)])
    assert run.errors == []
    assert any("no ESPN event" in note and str(GAME) in note for note in run.notes)
    assert summary_url(EVENT) not in client.urls


def test_the_scoreboard_of_a_day_is_read_once_for_the_games_of_that_day(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER)
    read_espn(run, [_game(conn), _game(conn)])
    assert client.urls.count(_day_url(conn)) == 1


def test_a_failed_scoreboard_is_a_note_and_counts_toward_the_stop(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    failing: dict[str, bytes | Exception] = {
        _day_url(conn): SourceError("espn", _day_url(conn), "HTTP 503")
    }
    run = _read(conn, failing)
    assert run.errors == []
    assert any("HTTP 503" in note for note in run.notes)
    assert conn.execute("SELECT COUNT(*) FROM espn_skater_toi").fetchone() == (0,)


def test_a_summary_with_no_skater_yet_is_never_a_known_gap(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    empty = json.loads(fixture("espn/summary_401803060.json"))
    for side in empty["boxscore"]["players"]:
        side["statistics"] = []
    for days in range(3):
        game = game_row(conn, GAME)
        assert game is not None
        run = RefreshRun(
            conn,
            FakeClient(_served(conn) | {summary_url(EVENT): json.dumps(empty).encode()}),
            LATER + timedelta(days=days),
        )
        read_espn(run, [game])
        assert run.errors == []
        assert any("may not" in note for note in run.notes)
    assert summary_url(EVENT) not in abandoned_urls(conn, ESPN_SUMMARY)


def test_a_refresh_reads_the_summary_of_the_game_that_the_scoreboard_lists(
    conn: sqlite3.Connection,
) -> None:
    report = refresh(conn, FakeClient(), now=NOW)
    assert report.errors == ()
    assert conn.execute("SELECT COUNT(DISTINCT game_id) FROM espn_skater_toi").fetchone() == (1,)
    assert any("no ESPN event" in note for note in report.notes)


def test_a_scoreboard_that_failed_twice_is_a_known_gap_and_is_not_asked_again(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    failing: dict[str, bytes | Exception] = {
        _day_url(conn): SourceError("espn", _day_url(conn), "HTTP 503")
    }
    for days in range(2):
        run = RefreshRun(conn, FakeClient(failing), LATER + timedelta(days=days))
        read_espn(run, [_game(conn)])
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(days=2))
    read_espn(run, [_game(conn)])
    assert _day_url(conn) not in client.urls
    assert conn.execute("SELECT COUNT(*) FROM espn_skater_toi").fetchone() == (0,)


def test_two_events_that_fit_the_game_are_a_note_and_no_read(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    board = json.loads(_board())
    twin = copy.deepcopy(board["events"][0])
    twin["id"] = "401803061"
    board["events"].append(twin)
    client = FakeClient(_served(conn) | {_day_url(conn): json.dumps(board).encode()})
    run = RefreshRun(conn, client, LATER)
    read_espn(run, [_game(conn)])
    assert any("2 ESPN events fit" in note for note in run.notes)
    assert summary_url(EVENT) not in client.urls


def test_a_failed_summary_is_not_read_again_within_a_day(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    failing = _served(conn) | {summary_url(EVENT): SourceError("espn", "u", "HTTP 503")}
    _read(conn, failing)
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert summary_url(EVENT) not in client.urls


def test_a_spent_time_budget_stops_the_read(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    run = RefreshRun(conn, FakeClient(_served(conn)), LATER, deadline=LATER)
    read_espn(run, [_game(conn)])
    assert run.timed_out
    assert any(
        "espn_summary: stopped, because the time ran out; 1 not tried" in n for n in run.notes
    )


def test_a_rebuild_of_the_summaries_does_not_meet_the_scoreboard(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    run = _read(conn, _served(conn))
    assert run.errors == []
    report = rebuild_source(conn, ESPN_SUMMARY, SUMMARY_PARSER)
    assert (report.games, report.derived, report.rejected) == (1, 1, 0)
    assert conn.execute(
        "SELECT source FROM observations WHERE url = ?", (_day_url(conn),)
    ).fetchall() == [(ESPN_EVENTS,)]
