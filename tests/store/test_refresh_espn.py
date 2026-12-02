"""Refresh reads the ESPN summary of final games and reconciles them (#35, #367)."""

import copy
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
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
from hockey_model.store import refresh_espn, refresh_revisit
from hockey_model.store.db import connect
from hockey_model.store.reads import game_row
from hockey_model.store.rebuild import rebuild_source
from hockey_model.store.refresh import refresh
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_espn import read_espn, revisit_espn, unmatch_url
from hockey_model.store.source_reads import ESPN_EVENTS, ESPN_SUMMARY, abandoned_urls

EVENT = "401803060"
LATER = NOW + timedelta(days=21)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _board(
    *, home: str = "EDM", away: str = "LA", event_id: str = EVENT, start: str = "2026-01-10T01:00Z"
) -> bytes:
    """The ESPN scoreboard of the day of the game: one event that fits stored game GAME."""
    payload = json.loads(fixture("espn/scoreboard_20261103.json"))
    event = copy.deepcopy(payload["events"][0])
    event["id"] = event_id
    event["date"] = start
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


def _summary_reads(conn: sqlite3.Connection) -> int:
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM observations WHERE source = ?", (ESPN_SUMMARY,)
    ).fetchone()
    return int(count)


def _read_on_the_game_day(conn: sqlite3.Connection) -> None:
    """Read the summary at the first hour after the game, which is before the first revisit."""
    read_espn(RefreshRun(conn, FakeClient(_served(conn)), NOW), [_game(conn)])


def test_a_summary_read_on_the_game_day_is_read_again_at_the_first_revisit(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _read_on_the_game_day(conn)
    assert _summary_reads(conn) == 1
    run = RefreshRun(conn, FakeClient(_served(conn)), NOW + timedelta(days=2))
    revisit_espn(run)
    assert run.errors == []
    assert _summary_reads(conn) == 2


def test_a_summary_that_no_revisit_day_has_passed_is_not_read_again(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _read_on_the_game_day(conn)
    client = FakeClient(_served(conn))
    revisit_espn(RefreshRun(conn, client, NOW + timedelta(days=1)))
    assert _summary_reads(conn) == 1
    assert client.urls == []


def test_a_revisit_reads_at_most_the_bound_and_names_the_rest(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconciled_game(conn)
    _read_on_the_game_day(conn)
    game = _game(conn)
    monkeypatch.setattr(refresh_espn, "reads_due", lambda *_args: [GAME, GAME + 1])
    monkeypatch.setattr(refresh_espn, "game_row", lambda *_args: game)
    monkeypatch.setattr(refresh_revisit, "MAX_REVISITS", 1)
    run = RefreshRun(conn, FakeClient(_served(conn)), NOW + timedelta(days=2))
    revisit_espn(run)
    assert _summary_reads(conn) == 2
    assert any("1 revisit(s) wait for the next refresh" in note for note in run.notes)


def test_a_due_game_with_no_row_is_named_and_its_summary_is_not_read(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconciled_game(conn)
    _read_on_the_game_day(conn)
    client = FakeClient(_served(conn))
    monkeypatch.setattr(refresh_espn, "game_row", lambda *_args: None)
    run = RefreshRun(conn, client, NOW + timedelta(days=2))
    revisit_espn(run)
    assert _summary_reads(conn) == 1
    assert client.urls == []
    assert any("1 due game(s) have no row in games" in note for note in run.notes)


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
    assert summary_url(EVENT) not in set(abandoned_urls(conn, ESPN_SUMMARY))


def test_a_refresh_reads_the_summary_of_the_game_that_the_scoreboard_lists(
    conn: sqlite3.Connection,
) -> None:
    report = refresh(conn, FakeClient(espn=True), now=NOW)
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


def _days(conn: sqlite3.Connection, count: int) -> list[GameRow]:
    """The stored game and ``count - 1`` copies of it on earlier days, newest first."""
    game = _game(conn)
    return [
        replace(game, game_id=game.game_id + n, start=game.start - timedelta(days=n))
        for n in range(count)
    ]


def _served_days(games: list[GameRow], failing: bool) -> dict[str, bytes | Exception]:
    """One scoreboard for each game, with one event of that game, and its summary."""
    served: dict[str, bytes | Exception] = {}
    for n, game in enumerate(games):
        event_id = f"40180306{n}"
        stamp = game.start.strftime("%Y-%m-%dT%H:%MZ")
        served[scoreboard_url(game_day_of(game.start))] = _board(event_id=event_id, start=stamp)
        served[summary_url(event_id)] = (
            SourceError("espn", "u", "HTTP 503")
            if failing
            else fixture("espn/summary_401803060.json")
        )
    return served


def test_known_gap_days_do_not_count_toward_the_stop(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconciled_game(conn)
    games = _days(conn, 4)[::-1]
    gaps = frozenset(scoreboard_url(game_day_of(g.start)) for g in games[:3])
    monkeypatch.setattr(
        RefreshRun,
        "skipped",
        lambda _run, source: gaps if source == ESPN_EVENTS else frozenset(),
    )
    client = FakeClient(_served_days(games, failing=False))
    run = RefreshRun(conn, client, LATER)
    read_espn(run, games)
    assert not any("stopped after" in note for note in run.notes)
    assert summary_url("401803063") in client.urls
    assert "espn_summary: 3 game(s) skipped, because every read failed" in run.notes


def test_a_good_scoreboard_does_not_reset_the_count_of_failed_summaries(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    games = _days(conn, 4)
    client = FakeClient(_served_days(games, failing=True))
    run = RefreshRun(conn, client, LATER)
    read_espn(run, games)
    assert any("stopped after 3 failed reads; 1 not tried" in note for note in run.notes)
    assert summary_url("401803063") not in client.urls


def test_a_failed_scoreboard_is_not_asked_again_within_a_day(conn: sqlite3.Connection) -> None:
    reconciled_game(conn)
    failing: dict[str, bytes | Exception] = {
        _day_url(conn): SourceError("espn", _day_url(conn), "HTTP 503")
    }
    _read(conn, failing)
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert _day_url(conn) not in client.urls
    waited = "espn_summary: 1 game(s) skipped, because the last read failed a day ago or less"
    assert waited in run.notes


def test_a_summary_that_failed_lately_or_is_a_known_gap_is_named(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _read(conn, _served(conn) | {summary_url(EVENT): SourceError("espn", "u", "HTTP 503")})
    run = RefreshRun(conn, FakeClient(_served(conn)), LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    waited = "espn_summary: 1 game(s) skipped, because the last read failed a day ago or less"
    assert waited in run.notes


def test_a_stored_team_that_the_maps_do_not_know_is_a_note_for_that_game(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    odd = replace(_game(conn), home="ZZZ")
    run = RefreshRun(conn, FakeClient(_served(conn)), LATER)
    read_espn(run, [odd, _game(conn)])
    assert any(str(odd.game_id) in note and "ZZZ" in note for note in run.notes)
    assert [row[0] for row in status_rows(conn)] == ["reconciled"]


def test_an_event_with_an_unknown_team_is_named_in_the_notes_of_the_run(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    board = json.loads(_board())
    extra = copy.deepcopy(board["events"][0])
    extra["id"] = "999"
    extra["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "ASG"
    board["events"].append(extra)
    run = RefreshRun(
        conn, FakeClient(_served(conn) | {_day_url(conn): json.dumps(board).encode()}), LATER
    )
    read_espn(run, [_game(conn)])
    assert any("ASG" in note for note in run.notes)
    assert conn.execute(
        "SELECT COUNT(DISTINCT obs_id) FROM espn_skater_toi WHERE game_id = ?", (GAME,)
    ).fetchone() == (1,)


def test_a_summary_that_is_a_known_gap_is_not_asked_for_and_is_named(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconciled_game(conn)
    gap = frozenset({summary_url(EVENT)})
    monkeypatch.setattr(
        RefreshRun, "skipped", lambda _run, source: gap if source == ESPN_SUMMARY else frozenset()
    )
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER)
    read_espn(run, [_game(conn)])
    assert summary_url(EVENT) not in client.urls
    assert "espn_summary: 1 game(s) skipped, because every read failed" in run.notes


def _scoreboard_requests(client: FakeClient) -> int:
    return sum("scoreboard" in url for url in client.urls)


def test_a_game_with_a_failed_summary_costs_no_scoreboard_request_while_it_waits(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _read(conn, _served(conn) | {summary_url(EVENT): SourceError("espn", "u", "HTTP 503")})
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert client.urls == []


def test_a_summary_that_is_a_known_gap_costs_no_scoreboard_request(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    failing = _served(conn) | {summary_url(EVENT): SourceError("espn", "u", "HTTP 503")}
    for days in range(2):
        read_espn(
            RefreshRun(conn, FakeClient(failing), LATER + timedelta(days=days)), [_game(conn)]
        )
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(days=2, hours=1))
    read_espn(run, [_game(conn)])
    assert client.urls == []
    assert "espn_summary: 1 game(s) skipped, because every read failed" in run.notes


def test_an_old_game_that_the_scoreboard_does_not_list_becomes_a_known_gap(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    other: dict[str, bytes | Exception] = {_day_url(conn): _board(home="TOR", away="MTL")}
    for days in (0, 2):
        client = FakeClient(other)
        run = RefreshRun(conn, client, LATER + timedelta(days=days))
        read_espn(run, [_game(conn)], settled=True)
        assert _scoreboard_requests(client) == 1
    assert unmatch_url(GAME) in set(abandoned_urls(conn, ESPN_SUMMARY))
    client = FakeClient(other)
    run = RefreshRun(conn, client, LATER + timedelta(days=4))
    read_espn(run, [_game(conn)], settled=True)
    assert client.urls == []
    assert "espn_summary: 1 game(s) skipped, because every read failed" in run.notes


def test_a_miss_of_a_game_in_the_plain_window_never_makes_a_known_gap(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    other: dict[str, bytes | Exception] = {_day_url(conn): _board(home="TOR", away="MTL")}
    for days in (0, 2, 4):
        read_espn(RefreshRun(conn, FakeClient(other), LATER + timedelta(days=days)), [_game(conn)])
    assert not abandoned_urls(conn, ESPN_SUMMARY)


def test_two_runs_of_one_day_do_not_close_the_gap_of_an_unmatched_game(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    other: dict[str, bytes | Exception] = {_day_url(conn): _board(home="TOR", away="MTL")}
    for hours in (0, 2):
        when = LATER + timedelta(hours=hours)
        read_espn(RefreshRun(conn, FakeClient(other), when), [_game(conn)], settled=True)
    assert not abandoned_urls(conn, ESPN_SUMMARY)


def test_a_game_that_the_scoreboard_does_not_list_asks_for_it_once_a_day(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    other: dict[str, bytes | Exception] = {_day_url(conn): _board(home="TOR", away="MTL")}
    _read(conn, other)
    soon = FakeClient(other)
    run = RefreshRun(conn, soon, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert _scoreboard_requests(soon) == 0
    assert any("no ESPN event" in note for note in run.notes)
    later = FakeClient(other)
    read_espn(RefreshRun(conn, later, LATER + timedelta(days=1, hours=1)), [_game(conn)])
    assert _scoreboard_requests(later) == 1


def test_a_summary_that_is_not_published_yet_is_asked_for_without_the_scoreboard(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    empty = json.loads(fixture("espn/summary_401803060.json"))
    for side in empty["boxscore"]["players"]:
        side["statistics"] = []
    _read(conn, _served(conn) | {summary_url(EVENT): json.dumps(empty).encode()})
    assert conn.execute("SELECT COUNT(*) FROM espn_skater_toi").fetchone() == (0,)
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert client.urls == [summary_url(EVENT)]
    assert conn.execute("SELECT COUNT(DISTINCT game_id) FROM espn_skater_toi").fetchone() == (1,)


def test_the_games_of_a_day_with_a_failed_scoreboard_are_counted_in_a_note(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    failing: dict[str, bytes | Exception] = {
        _day_url(conn): SourceError("espn", _day_url(conn), "HTTP 503")
    }
    run = RefreshRun(conn, FakeClient(failing), LATER)
    read_espn(run, [_game(conn), replace(_game(conn), game_id=GAME + 1)])
    expected = (
        "espn_summary: 2 game(s) wait for the scoreboard of their day, which failed in this read"
    )
    assert expected in run.notes


def test_a_corrupt_stored_scoreboard_costs_one_request_and_stops_nothing(
    conn: sqlite3.Connection,
) -> None:
    reconciled_game(conn)
    _read(conn, _served(conn) | {summary_url(EVENT): SourceError("espn", "u", "HTTP 503")})
    conn.execute("DELETE FROM observations WHERE source = ?", (ESPN_SUMMARY,))
    conn.execute(
        "UPDATE payloads SET body = x'00' WHERE sha256 IN"
        " (SELECT sha256 FROM observations WHERE source = ?)",
        (ESPN_EVENTS,),
    )
    client = FakeClient(_served(conn))
    run = RefreshRun(conn, client, LATER + timedelta(hours=2))
    read_espn(run, [_game(conn)])
    assert run.errors == []
    assert client.urls == [_day_url(conn)]
