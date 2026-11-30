"""The backfill reads the older final games that have no good read of an event source (#369)."""

import copy
import json
import logging
import sqlite3
import tempfile
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from events_support import START
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from refresh_support import NOW, FakeClient, fixture, minute_clock
from seeding import add_game

from hockey_model import progress
from hockey_model.game_day import game_day_of
from hockey_model.sources.errors import SourceError
from hockey_model.sources.espn_events import scoreboard_url
from hockey_model.sources.espn_summary import summary_url
from hockey_model.sources.nhl_events import pbp_url
from hockey_model.sources.nhl_shifts import shifts_url
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER
from hockey_model.store import refresh_event_backfill as module
from hockey_model.store.db import connect
from hockey_model.store.refresh import refresh
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_event_backfill import (
    FIRST_READ_DAYS,
    espn_sample,
    event_backfill,
    past_seasons,
)
from hockey_model.store.refresh_events import events
from hockey_model.store.source_reads import ESPN_SUMMARY, NHL_PBP, NHL_SHIFTS
from hockey_model.store.sportsbettr_import import import_games
from hockey_model.store.sportsbettr_source import SourceGame
from hockey_model.store_cli_refresh import _report_json

FIRST_DAY = date(2014, 10, 1)
OLD = NOW - timedelta(days=FIRST_READ_DAYS + 30)
OLDER = OLD - timedelta(days=60)
OLD_SEASON = 20252026


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


def _game(
    conn: sqlite3.Connection, game_id: int, start: datetime, *, season: int = OLD_SEASON
) -> None:
    add_game(conn, game_id, start.isoformat(), home="EDM", away="LAK", season=season)
    conn.commit()


def _run(
    conn: sqlite3.Connection,
    client: FakeClient,
    now: datetime = NOW,
    *,
    backfill: bool = True,
    retry: bool = False,
) -> RefreshRun:
    run = RefreshRun(conn, client, now, FIRST_DAY if backfill else None, retry_skipped=retry)
    event_backfill(run)
    return run


def _count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608


def test_a_game_older_than_the_window_is_read_by_the_backfill_and_not_by_a_plain_refresh(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    plain = FakeClient()
    events(RefreshRun(conn, plain, NOW))
    assert pbp_url(2024020500) not in plain.urls
    assert _count(conn, "observations") == 0
    client = FakeClient()
    run = _run(conn, client)
    assert run.errors == []
    assert {pbp_url(2024020500), shifts_url(2024020500)} <= set(client.urls)
    assert conn.execute("SELECT source, status FROM observations ORDER BY source").fetchall() == [
        (NHL_PBP, "ok"),
        (NHL_SHIFTS, "ok"),
    ]


def test_a_plain_refresh_does_not_read_the_older_games_even_with_the_step_for_it(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    _run(conn, client, backfill=False)
    assert client.urls == []


def test_a_game_of_2014_15_is_read_in_its_older_feed_shape(conn: sqlite3.Connection) -> None:
    start = datetime(2014, 10, 8, 23, 0, tzinfo=UTC)
    add_game(conn, 2014020001, start.isoformat(), home="TOR", away="MTL", season=20142015)
    conn.commit()
    served: dict[str, bytes | Exception] = {
        pbp_url(2014020001): fixture("nhl/pbp_2014020001.json"),
        shifts_url(2014020001): fixture("nhl/shifts_2014020001.json"),
    }
    run = _run(conn, FakeClient(served))
    assert run.errors == []
    assert _count(conn, "pbp_events") == 339
    assert _count(conn, "shifts") == 821
    assert _count(conn, "pbp_roster") == 40


def test_the_newest_games_are_read_first(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    _run(conn, client)
    asked = [url for url in client.urls if "play-by-play" in url]
    assert asked == [pbp_url(2024020500), pbp_url(2024020400)]


def test_a_game_from_before_the_first_day_is_left_alone(conn: sqlite3.Connection) -> None:
    """The count excludes a game from before --backfill-from, so zero means zero (#392)."""
    _game(conn, 2013020001, datetime(2013, 10, 1, tzinfo=UTC), season=20132014)
    client = FakeClient()
    run = _run(conn, client)
    assert client.urls == []
    assert run.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 0}


def _empty_pbp(game_id: int) -> dict[str, bytes | Exception]:
    empty = json.loads(fixture("nhl/pbp_2025020709.json"))
    empty["id"], empty["plays"] = game_id, []
    return {pbp_url(game_id): json.dumps(empty).encode()}


def test_an_old_game_with_an_empty_feed_becomes_a_known_gap_after_two_reads(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    served = _empty_pbp(2024020500)
    clients = [FakeClient(served) for _ in range(4)]
    _run(conn, clients[0])
    soon = _run(conn, clients[1], NOW + timedelta(hours=1))
    second = _run(conn, clients[2], NOW + timedelta(days=2))
    third = _run(conn, clients[3], NOW + timedelta(days=4))
    asked = [client.urls.count(pbp_url(2024020500)) for client in clients]
    assert asked == [1, 0, 1, 0]
    assert any("two such reads make a known gap" in note for note in second.notes)
    assert soon.errors == second.errors == third.errors == []
    assert third.events_unread[NHL_PBP] == 1


def test_an_empty_feed_does_not_stop_the_read_of_the_games_after_it(
    conn: sqlite3.Connection,
) -> None:
    ids = [2024020500 + number for number in range(5)]
    for number, game_id in enumerate(ids):
        _game(conn, game_id, OLD - timedelta(days=number))
    served: dict[str, bytes | Exception] = {}
    for game_id in ids[:4]:
        served.update(_empty_pbp(game_id))
    client = FakeClient(served)
    run = _run(conn, client)
    assert pbp_url(ids[4]) in client.urls
    assert not any("stopped after" in note for note in run.notes)


def test_a_game_of_the_plain_window_with_an_empty_feed_is_never_a_gap(
    conn: sqlite3.Connection,
) -> None:
    recent = NOW - timedelta(days=2)
    _game(conn, 2024020500, recent)
    served = _empty_pbp(2024020500)
    for days in (0, 2, 4, 6):
        client = FakeClient(served)
        events(RefreshRun(conn, client, NOW + timedelta(days=days)))
        assert client.urls.count(pbp_url(2024020500)) == 1


def test_an_old_summary_with_no_skaters_becomes_a_known_gap(conn: sqlite3.Connection) -> None:
    _season(conn, 20242025, 1)
    start = datetime.fromisoformat(conn.execute("SELECT start_utc FROM games").fetchone()[0])
    served: dict[str, bytes | Exception] = {
        scoreboard_url(game_day_of(start)): _board(start, "401800001")
    }
    summary = json.loads(fixture("espn/summary_401803060.json"))
    summary["header"]["id"] = "401800001"
    for side in summary["boxscore"]["players"]:
        side["statistics"] = []
    url = summary_url("401800001")
    served[url] = json.dumps(summary).encode()
    clients = [FakeClient(served) for _ in range(3)]
    for client, days in zip(clients, (0, 2, 4), strict=True):
        _run(conn, client, datetime(2026, 1, 10, tzinfo=UTC) + timedelta(days=days))
    assert [client.urls.count(url) for client in clients] == [1, 1, 0]


def _gap(conn: sqlite3.Connection) -> None:
    """Two failed reads of both feeds, a day apart, make a known gap."""
    failing: dict[str, bytes | Exception] = {
        url: SourceError("nhl", url, "HTTP 503")
        for url in (pbp_url(2024020500), shifts_url(2024020500))
    }
    for days in (1, 3):
        _run(conn, FakeClient(failing), NOW + timedelta(days=days))


def test_a_known_gap_stays_a_gap_for_the_backfill_unless_it_retries_skipped(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    _gap(conn)
    later = NOW + timedelta(days=10)
    plain = FakeClient()
    run = _run(conn, plain, later)
    assert plain.urls == []
    assert run.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 1}
    retry = FakeClient()
    _run(conn, retry, later + timedelta(hours=1), retry=True)
    assert {pbp_url(2024020500), shifts_url(2024020500)} <= set(retry.urls)
    assert _count(conn, "pbp_events") > 0


def test_a_stopped_read_still_names_the_gaps_that_it_passed(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020500, OLD)
    _gap(conn)
    _game(conn, 2024020400, OLDER)
    later = NOW + timedelta(days=10)
    run = RefreshRun(
        conn,
        FakeClient(),
        later,
        FIRST_DAY,
        clock=minute_clock(later),
        deadline=later + timedelta(minutes=1),
    )
    event_backfill(run)
    assert f"{NHL_PBP}: 1 game(s) skipped, because every read failed" in run.notes
    assert any("time ran out" in note for note in run.notes)


def test_an_imported_game_is_read_natively_by_the_backfill(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020500, OLD)
    plays = json.loads(fixture("nhl/pbp_2025020709.json"))["plays"][:5]
    imported = SourceGame("2024020500", OLD, "x", 5, tuple(plays))
    import_games(conn, [imported], NOW)
    client = FakeClient()
    run = _run(conn, client)
    assert pbp_url(2024020500) in client.urls
    native = conn.execute(
        "SELECT COUNT(*) FROM observations WHERE source = ? AND parser != ?",
        (NHL_PBP, IMPORT_PARSER),
    ).fetchone()
    assert native == (1,)
    assert run.events_unread[NHL_PBP] == 0


def test_the_report_counts_the_older_games_that_stay_without_a_read(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    _game(conn, 2024020501, OLD - timedelta(days=1))
    served: dict[str, bytes | Exception] = {
        pbp_url(2024020501): SourceError("nhl", "u", "HTTP 503")
    }
    run = _run(conn, FakeClient(served))
    assert run.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 0}


def test_the_first_day_is_an_eastern_game_day(conn: sqlite3.Connection) -> None:
    # 22:00 on 30 September and 21:00 on 1 October in Eastern time. The first game is before
    # the floor of the dataset, so neither the reads nor the count hold it (#392).
    _game(conn, 2014020001, datetime(2014, 10, 1, 2, 0, tzinfo=UTC), season=20142015)
    _game(conn, 2014020002, datetime(2014, 10, 2, 1, 0, tzinfo=UTC), season=20142015)
    client = FakeClient()
    run = _run(conn, client)
    asked = [url for url in client.urls if "play-by-play" in url]
    assert asked == [pbp_url(2014020002)]
    assert run.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 0}


def test_a_plain_refresh_counts_and_does_not_add_a_note(conn: sqlite3.Connection) -> None:
    """A plain refresh without an event budget counts the backlog and reads none of it."""
    _game(conn, 2024020500, OLD)
    run = _run(conn, FakeClient(), backfill=False)
    assert run.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 1}
    assert not any("backfill" in note for note in run.notes)


def test_a_feed_that_is_empty_for_good_does_not_make_the_backfill_incomplete(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    run = _run(conn, FakeClient({pbp_url(2024020500): b'{"id": 2024020500, "plays": []}'}))
    assert run.backfill_complete is None


def test_a_stop_of_the_event_reads_does_not_make_the_schedule_backfill_incomplete(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    now = datetime(2026, 1, 10, tzinfo=UTC)
    run = RefreshRun(conn, FakeClient(), now, FIRST_DAY, deadline=now - timedelta(minutes=1))
    run.backfill_complete = True
    event_backfill(run)
    assert run.timed_out
    assert run.backfill_complete is True
    assert run.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 1}


# The sample of ESPN summaries.


def _season(conn: sqlite3.Connection, season: int, count: int, *, kind: int = 2) -> list[int]:
    ids = []
    for number in range(1, count + 1):
        game_id = (season // 10_000) * 1_000_000 + kind * 10_000 + number
        start = datetime(season // 10_000, 10, 1, tzinfo=UTC) + timedelta(days=number)
        add_game(conn, game_id, start.isoformat(), "EDM", "LAK", season=season, game_type=kind)
        ids.append(game_id)
    conn.commit()
    return ids


@pytest.mark.parametrize("count", [0, 1, 149, 150, 151, 200])
def test_the_sample_is_the_documented_choice_of_at_most_150_regular_season_games(
    conn: sqlite3.Connection, count: int
) -> None:
    ids = _season(conn, 20142015, count)
    _season(conn, 20142015, 30, kind=1)
    add_game(conn, 2014029999, START, season=20142015, state="LIVE")
    sample = espn_sample(conn, 20142015)
    assert len(sample) == min(150, count)
    assert set(sample) <= set(ids)
    assert espn_sample(conn, 20142015) == sample


def test_the_sample_does_not_change_with_the_python_version(conn: sqlite3.Connection) -> None:
    _season(conn, 20142015, 200)
    assert espn_sample(conn, 20142015)[:5] == [
        2014020068,
        2014020118,
        2014020067,
        2014020008,
        2014020052,
    ]


def test_the_sample_of_one_season_holds_only_games_of_that_season(conn: sqlite3.Connection) -> None:
    mine = _season(conn, 20142015, 10)
    _season(conn, 20152016, 10)
    assert set(espn_sample(conn, 20142015)) == set(mine)


def test_a_season_is_sampled_only_when_it_is_over(conn: sqlite3.Connection) -> None:
    # Every regular season from 2014-15 opens in October, so the first day of 1 October keeps
    # 2014-15 and the calendar keeps 2013-14 out (#369).
    for season in (20132014, 20142015, 20242025, 20252026):
        _season(conn, season, 2)
    today = date(2026, 1, 10)
    assert past_seasons(conn, FIRST_DAY, today) == [20242025, 20142015]
    assert past_seasons(conn, FIRST_DAY, date(2026, 6, 30)) == [20242025, 20142015]
    assert past_seasons(conn, FIRST_DAY, date(2026, 7, 1)) == [20252026, 20242025, 20142015]


def _from_middle_of_2014_15(conn: sqlite3.Connection) -> None:
    """Store the games that a fresh backfill from 2015-01-10 writes, and nothing earlier."""
    for number, day in enumerate((date(2015, 1, 10), date(2015, 1, 11)), start=1):
        start = datetime(day.year, day.month, day.day, 23, tzinfo=UTC)
        add_game(conn, 2014020000 + number, start.isoformat(), "EDM", "LAK", season=20142015)
    conn.commit()


def test_a_fresh_store_from_the_middle_of_a_season_does_not_sample_it(
    conn: sqlite3.Connection,
) -> None:
    # A fresh backfill stores its first game at the first day, so the earliest stored game of a
    # season that the first day cuts in half is that day. A first day that is on or before the
    # opening day of the season keeps it; a later one leaves it out.
    _from_middle_of_2014_15(conn)
    today = date(2026, 1, 10)
    assert past_seasons(conn, date(2014, 10, 1), today) == [20142015]
    assert past_seasons(conn, date(2015, 1, 10), today) == []
    # The sample of a season is a function of its games, so a caller that names the season
    # gets the games that the store holds. `past_seasons` is the gate, and it stays shut.
    assert len(espn_sample(conn, 20142015)) == 2


def test_a_backfill_from_the_middle_of_a_season_asks_espn_for_no_summary(
    conn: sqlite3.Connection,
) -> None:
    _from_middle_of_2014_15(conn)
    client = FakeClient()
    run = RefreshRun(conn, client, datetime(2026, 1, 10, tzinfo=UTC), date(2015, 1, 10))
    event_backfill(run)
    assert not [url for url in client.urls if "espn" in url]


@pytest.mark.parametrize(
    ("first_day", "kept"),
    [(date(2014, 9, 1), True), (date(2014, 10, 1), True), (date(2014, 10, 2), False)],
)
def test_the_regular_season_opening_day_is_the_bound_of_a_season(
    conn: sqlite3.Connection, first_day: date, kept: bool
) -> None:
    # 2014-15 opened on 8 October, so 1 October is still on or before the opening day.
    _season(conn, 20142015, 3)
    expected = [20142015] if kept else []
    assert past_seasons(conn, first_day, date(2026, 1, 10), []) == expected


def test_a_regular_season_game_before_the_bound_drops_the_season_with_a_note(
    conn: sqlite3.Connection,
) -> None:
    # A world tour can open a season in September, as the 2007-08 London games did. The store
    # may then hold the season from the middle, so the season waits and the run says why.
    add_game(
        conn,
        2014020009,
        datetime(2014, 9, 30, 23, tzinfo=UTC).isoformat(),
        "EDM",
        "LAK",
        season=20142015,
    )
    _season(conn, 20142015, 3)
    _season(conn, 20242025, 3)
    today = date(2026, 1, 10)
    notes: list[str] = []
    assert past_seasons(conn, FIRST_DAY, today, notes) == [20242025]
    assert notes == [
        f"{ESPN_SUMMARY}: season 20142015 left out of the sample, because its regular season"
        " opened on 2014-09-30, before 2014-10-01"
    ]
    client = FakeClient()
    run = _run(conn, client, datetime(2026, 1, 10, tzinfo=UTC))
    assert set(notes) <= set(run.notes)
    old = {scoreboard_url(date(2014, 10, 1) + timedelta(days=number)) for number in (1, 2, 3)}
    assert not old & set(client.urls)


def test_a_preseason_game_before_the_bound_does_not_drop_the_season(
    conn: sqlite3.Connection,
) -> None:
    add_game(
        conn,
        2014010001,
        datetime(2014, 9, 20, 23, tzinfo=UTC).isoformat(),
        "EDM",
        "LAK",
        season=20142015,
        game_type=1,
    )
    _season(conn, 20142015, 3)
    notes: list[str] = []
    assert past_seasons(conn, FIRST_DAY, date(2026, 1, 10), notes) == [20142015]
    assert notes == []


def test_the_sample_starts_with_the_oldest_season_that_the_first_day_covers(
    conn: sqlite3.Connection,
) -> None:
    for season in (20132014, 20142015, 20152016, 20162017):
        _season(conn, season, 2)
    today = date(2026, 1, 10)
    assert past_seasons(conn, date(2014, 10, 1), today) == [20162017, 20152016, 20142015]
    assert past_seasons(conn, date(2014, 10, 2), today) == [20162017, 20152016]


def _board(game_start: datetime, event_id: str) -> bytes:
    payload = json.loads(fixture("espn/scoreboard_20261103.json"))
    event = copy.deepcopy(payload["events"][0])
    event["id"] = event_id
    event["date"] = game_start.strftime("%Y-%m-%dT%H:%MZ")
    for competitor in event["competitions"][0]["competitors"]:
        competitor["team"]["abbreviation"] = "EDM" if competitor["homeAway"] == "home" else "LA"
    payload["events"] = [event]
    return json.dumps(payload).encode()


def test_the_backfill_reads_the_summaries_of_the_sample_of_a_past_season_only(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "SAMPLE_SIZE", 2)
    past = _season(conn, 20242025, 4)
    current = _season(conn, 20252026, 3)
    served: dict[str, bytes | Exception] = {}
    for number, game_id in enumerate(past + current, start=1):
        row = conn.execute("SELECT start_utc FROM games WHERE game_id = ?", (game_id,)).fetchone()
        start = datetime.fromisoformat(row[0])
        day = game_day_of(start)
        served[scoreboard_url(day)] = _board(start, f"4018{number:05d}")
    run = _run(conn, FakeClient(served), datetime(2026, 1, 10, tzinfo=UTC))
    read = {
        row[0]
        for row in conn.execute(
            "SELECT key FROM observations WHERE source = ? AND status = 'ok'", (ESPN_SUMMARY,)
        )
    }
    sample = espn_sample(conn, 20242025)
    assert len(sample) == 2
    assert read == {str(game_id) for game_id in sample}
    assert not read & {str(game_id) for game_id in current}
    assert run.errors == []


def test_the_time_budget_stops_the_backfill_and_the_newest_game_is_read_first(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    run = RefreshRun(
        conn,
        client,
        NOW,
        FIRST_DAY,
        clock=minute_clock(),
        deadline=NOW + timedelta(minutes=1),
    )
    event_backfill(run)
    asked = [url for url in client.urls if "play-by-play" in url]
    assert asked == [pbp_url(2024020500)]
    assert any("time ran out" in note for note in run.notes)
    assert run.events_unread[NHL_PBP] == 1


def test_a_refresh_with_a_backfill_reads_the_old_games_and_reports_the_count(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    report = refresh(conn, FakeClient(), now=NOW, backfill_from=FIRST_DAY)
    assert report.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 0}
    assert _count(conn, "pbp_events") > 0
    assert _report_json(report)["events_unread"] == {NHL_PBP: 0, NHL_SHIFTS: 0}


def test_a_refresh_without_a_backfill_reports_the_count_and_reads_nothing_old(
    conn: sqlite3.Connection,
) -> None:
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    report = refresh(conn, client, now=NOW)
    assert report.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 1}
    assert pbp_url(2024020500) not in client.urls


@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(count=st.integers(0, 260), season=st.sampled_from([20142015, 20182019, 20232024]))
def test_the_sample_is_a_stable_subset_of_the_regular_season_games_of_the_season(
    count: int, season: int
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "store.db")
        mine = _season(conn, season, count)
        _season(conn, season + 10_001, 5)
        _season(conn, season, 7, kind=3)
        first = espn_sample(conn, season)
        conn.close()
    assert len(first) == len(set(first)) == min(module.SAMPLE_SIZE, count)
    assert set(first) <= set(mine)


@settings(
    max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(count=st.integers(151, 300), season=st.sampled_from([20142015, 20232024]))
def test_a_game_that_joins_a_season_changes_the_sample_by_one_game_at_most(
    count: int, season: int
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "store.db")
        _season(conn, season, count)
        before = espn_sample(conn, season)
        extra = (season // 10_000) * 1_000_000 + 20_000 + count + 1
        add_game(conn, extra, START, season=season)
        conn.commit()
        after = espn_sample(conn, season)
        conn.close()
    assert len(set(after) - set(before)) <= 1


def test_the_sample_waits_for_a_complete_schedule(conn: sqlite3.Connection) -> None:
    _season(conn, 20242025, 3)
    client = FakeClient()
    now = datetime(2026, 1, 10, tzinfo=UTC)
    run = RefreshRun(conn, client, now, FIRST_DAY, backfill_complete=False)
    event_backfill(run)
    assert not [url for url in client.urls if "espn" in url]
    assert any("sample skipped" in note for note in run.notes)
    # The schedule step does not set backfill_complete, and a source failure can set it too, so
    # the note names the condition and not the schedule step.
    assert any("every window" in note for note in run.notes)


def test_a_fault_of_the_event_backfill_does_not_stop_the_live_feeds(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> list[int]:
        raise RuntimeError("probe")

    monkeypatch.setattr(module, "unread_before_window", fail)
    client = FakeClient()
    with pytest.raises(RuntimeError, match="probe"):
        refresh(conn, client, now=NOW, backfill_from=FIRST_DAY)
    assert any("dailyfaceoff" in url for url in client.urls)
    assert any(url.endswith("/injuries") for url in client.urls)


def _refuse_every_scoreboard(conn: sqlite3.Connection) -> dict[str, bytes | Exception]:
    refusal = SourceError("espn", "u", "HTTP 503")
    days = {
        game_day_of(datetime.fromisoformat(row[0]))
        for row in conn.execute("SELECT start_utc FROM games")
    }
    return {scoreboard_url(day): refusal for day in days}


def test_a_refusing_scoreboard_host_stops_the_sample_for_every_season(
    conn: sqlite3.Connection,
) -> None:
    for season in (20232024, 20242025):
        _season(conn, season, 6)
    served = _refuse_every_scoreboard(conn)
    client = FakeClient(served)
    run = _run(conn, client, datetime(2026, 1, 10, tzinfo=UTC))
    assert len([url for url in client.urls if url in served]) == 3
    assert any("1 later season(s) not tried" in note for note in run.notes)


def test_a_few_unread_games_in_each_season_do_not_reset_the_stop(conn: sqlite3.Connection) -> None:
    # After a first run most of a sample is read, so each season has a few games left. The count
    # of failed reads must carry from one season to the next (#369).
    for season in (20222023, 20232024, 20242025):
        _season(conn, season, 3)
    served = _refuse_every_scoreboard(conn)
    client = FakeClient(served)
    run = _run(conn, client, datetime(2026, 1, 10, tzinfo=UTC))
    assert len([url for url in client.urls if url in served]) == 3
    assert any("stopped after 3 failed reads; 2 season(s) not tried" in note for note in run.notes)


def test_a_spent_budget_names_the_seasons_of_the_sample_that_it_did_not_try(
    conn: sqlite3.Connection,
) -> None:
    for season in (20232024, 20242025):
        _season(conn, season, 3)
    now = datetime(2026, 1, 10, tzinfo=UTC)
    run = RefreshRun(conn, FakeClient(), now, FIRST_DAY, deadline=now - timedelta(minutes=1))
    event_backfill(run)
    assert any("2 season(s) not tried" in note for note in run.notes)
    assert run.timed_out


# --- the event backlog of a plain refresh (#392) -------------------------------


def _event_run(
    conn: sqlite3.Connection,
    client: FakeClient,
    *,
    seconds: int | None = 600,
    now: datetime = NOW,
) -> RefreshRun:
    """Return a plain refresh run with an event budget of ``seconds``, or with none.

    The clock ticks one minute for each call, as ``minute_clock`` does, so a budget of a few
    minutes stops the read after a few games.
    """
    run = RefreshRun(
        conn,
        client,
        now,
        None,
        clock=minute_clock(now),
        events_budget=None if seconds is None else timedelta(seconds=seconds),
    )
    event_backfill(run)
    return run


def test_a_plain_refresh_with_a_budget_reads_an_older_game_of_a_backfilled_store(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """A store with the backfilled marker still reads its backlog when a budget is set (#392).

    The daily prepare writes the marker and then runs a plain refresh, so the store here holds
    the marker too. Before #392 that refresh only counted the game, so the count never fell.
    """
    # The daily prepare reads the marker and not a line of the store, so no code here opens it.
    (tmp_path / "store.db.backfilled").touch()
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    report = refresh(
        conn,
        client,
        now=NOW,
        backfill_from=None,
        clock=minute_clock(),
        events_budget=timedelta(minutes=10),
    )
    assert {pbp_url(2024020500), shifts_url(2024020500)} <= set(client.urls)
    # A game with a good read of both sources leaves the count, so the read wrote the rows.
    assert report.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 0}


def test_a_plain_refresh_without_a_budget_reads_no_event_of_the_backlog(
    conn: sqlite3.Connection,
) -> None:
    """The read needs its own budget, so a plain refresh of the model inputs reads nothing old."""
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    _event_run(conn, client, seconds=None)
    assert client.urls == []


def test_the_backlog_reads_the_newest_game_first(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    _event_run(conn, client)
    asked = [url for url in client.urls if "play-by-play" in url]
    assert asked == [pbp_url(2024020500), pbp_url(2024020400)]


def test_the_backlog_budget_stops_the_read_and_names_the_rest(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020300, OLDER - timedelta(days=60))
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    run = _event_run(conn, client, seconds=120)
    # The clock ticks one minute for each game, so a budget of two minutes reads one game.
    assert [url for url in client.urls if "play-by-play" in url] == [pbp_url(2024020500)]
    assert run.events_timed_out
    assert any("event backlog budget ran out; 2 not tried" in note for note in run.notes)
    assert run.events_unread == {NHL_PBP: 2, NHL_SHIFTS: 3}


def test_the_backlog_budget_does_not_make_the_backfill_incomplete(
    conn: sqlite3.Connection,
) -> None:
    """A report day that stops its backlog read is not a backfill that stopped early."""
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    run = _event_run(conn, FakeClient(), seconds=120)
    assert run.timed_out is False
    assert run.backfill_complete is None


def test_a_short_budget_leaves_the_second_source_for_the_next_run(
    conn: sqlite3.Connection,
) -> None:
    """One budget covers both sources, and a spent budget hands the next turn over (#392).

    A budget that covers one game reads the play-by-play and leaves the shift chart, and the
    next run gives the shift chart the first turn, because the play-by-play has nothing newer.
    """
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    client = FakeClient()
    run = _event_run(conn, client, seconds=120)
    assert [url for url in client.urls if "shift" in url] == []
    assert run.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 2}
    second = FakeClient()
    _event_run(conn, second, seconds=120)
    assert [url for url in second.urls if "play-by-play" in url] == []
    assert [url for url in second.urls if "shift" in url] == [shifts_url(2024020500)]


def test_the_source_with_the_newest_unread_game_reads_first(conn: sqlite3.Connection) -> None:
    """The head of the turn follows the newest game, so it changes from one run to the next.

    Both sources have the same newest game on the first run, and the play-by-play takes the
    turn. A later run with a budget that covers both games reads the shift chart first, because
    its newest unread game is still the newer one.
    """
    _game(conn, 2024020400, OLDER)
    _game(conn, 2024020500, OLD)
    first = FakeClient()
    _event_run(conn, first, seconds=120)
    assert [url for url in first.urls if "shift" in url] == []
    second = FakeClient()
    _event_run(conn, second, seconds=900)
    asked = [url for url in second.urls if "play-by-play" in url or "shift" in url]
    assert asked == [shifts_url(2024020500), shifts_url(2024020400), pbp_url(2024020400)]


def test_the_year_of_the_newest_unread_game_names_the_read(conn: sqlite3.Connection) -> None:
    """A run says which year of the backlog it works on, so a reader can follow the advance."""
    _game(conn, 2024020500, datetime(2024, 11, 1, 23, 0, tzinfo=UTC), season=20242025)
    run = _event_run(conn, FakeClient())
    assert run.events_year == 20242025


def test_the_year_comes_from_the_game_day_of_the_newest_game(conn: sqlite3.Connection) -> None:
    """The season of a game comes from its Eastern game day, as the rest of the store says.

    The game starts at 22:00 Eastern on 31 August, which is 1 September in UTC. The season opens
    in September, so the game day falls in the season that closed, and the UTC date does not.
    """
    _game(conn, 2025020500, datetime(2025, 9, 1, 2, 0, tzinfo=UTC), season=20242025)
    run = _event_run(conn, FakeClient())
    assert run.events_year == 20242025


def test_a_later_run_reaches_the_year_below_the_newest(conn: sqlite3.Connection) -> None:
    """The year falls with the count, because the read leaves the newest year behind it.

    Each run reads one game, because the clock ticks a minute for each read and the budget holds
    two. The runs give the sources turns, so the newest year leaves one game at a time.
    """
    later = NOW + timedelta(days=5)
    _game(conn, 2024020400, datetime(2024, 11, 1, 23, 0, tzinfo=UTC), season=20242025)
    _game(conn, 2023020400, datetime(2023, 11, 1, 23, 0, tzinfo=UTC), season=20232024)
    first = _event_run(conn, FakeClient(), seconds=None, now=later)
    assert first.events_unread == {NHL_PBP: 2, NHL_SHIFTS: 2}
    second = _event_run(conn, FakeClient(), seconds=120, now=later)
    assert second.events_timed_out is True
    assert second.events_year == 20242025
    assert second.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 2}
    third = _event_run(conn, FakeClient(), seconds=120, now=later)
    assert third.events_year == 20242025
    assert third.events_unread == {NHL_PBP: 1, NHL_SHIFTS: 1}
    fourth = _event_run(conn, FakeClient(), seconds=120, now=later)
    assert fourth.events_year == 20232024
    assert fourth.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 1}
    fifth = _event_run(conn, FakeClient(), seconds=120, now=later)
    assert fifth.events_year == 20232024
    assert fifth.events_unread == {NHL_PBP: 0, NHL_SHIFTS: 0}
    sixth = _event_run(conn, FakeClient(), now=later)
    assert sixth.events_year is None


def test_an_empty_backlog_names_no_year(conn: sqlite3.Connection) -> None:
    """A store with nothing left to read says no year, because the read did not run."""
    run = _event_run(conn, FakeClient())
    assert run.events_year is None


def test_the_report_names_the_year_and_the_event_stop(conn: sqlite3.Connection) -> None:
    _game(conn, 2024020500, datetime(2024, 11, 1, 23, 0, tzinfo=UTC), season=20242025)
    report = refresh(
        conn,
        FakeClient(),
        now=NOW,
        clock=minute_clock(),
        events_budget=timedelta(minutes=10),
    )
    payload = _report_json(report)
    assert payload["events_year"] == 20242025
    assert payload["events_timed_out"] is False
    assert payload["events_unread"] == {NHL_PBP: 0, NHL_SHIFTS: 0}


def test_the_progress_line_names_the_year_that_the_backlog_read_takes(
    conn: sqlite3.Connection,
) -> None:
    """The log of the refresh names the year, so an operator reads the advance of the backlog."""
    _game(conn, 2024020500, datetime(2024, 11, 1, 23, 0, tzinfo=UTC), season=20242025)
    lines: list[str] = []

    class _Lines(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = _Lines()
    progress.LOGGER.addHandler(handler)
    level = progress.LOGGER.level
    progress.LOGGER.setLevel(logging.INFO)
    try:
        _event_run(conn, FakeClient())
    finally:
        progress.LOGGER.removeHandler(handler)
        progress.LOGGER.setLevel(level)
    started = [line for line in lines if "nhl_pbp[year-20242025] start" in line]
    assert started == [
        "progress refresh nhl_pbp[year-20242025] start elapsed=0.0s done=0/1 budget_left=600s"
    ]


def test_the_progress_line_of_the_backlog_names_the_event_budget(conn: sqlite3.Connection) -> None:
    """The event budget is the budget of the backlog step, so its progress line shows it."""
    _game(conn, 2024020500, OLD)
    lines: list[str] = []

    class _Lines(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = _Lines()
    progress.LOGGER.addHandler(handler)
    level = progress.LOGGER.level
    progress.LOGGER.setLevel(logging.INFO)
    try:
        _event_run(conn, FakeClient())
    finally:
        progress.LOGGER.removeHandler(handler)
        progress.LOGGER.setLevel(level)
    assert any("budget_left=" in line for line in lines if "start" in line)


def test_a_known_gap_at_the_head_of_one_source_does_not_starve_the_other(
    conn: sqlite3.Connection,
) -> None:
    """The turn and the year follow the newest due game, not the newest unread game (#395).

    The newest shift chart is a known gap. The play-by-play of that game is good, and four older
    games have no read of either source. The gap holds no turn, so the play-by-play reads.
    """
    _game(conn, 2024020500, OLD)
    gap = shifts_url(2024020500)
    failing: dict[str, bytes | Exception] = {gap: SourceError("nhl", gap, "HTTP 503")}
    # Two failed reads a day apart make the shift chart a known gap.
    for days in (1, 3):
        _run(conn, FakeClient(failing), NOW + timedelta(days=days))
    for n, game_id in enumerate((2024020400, 2024020300, 2024020200, 2024020100), start=1):
        _game(conn, game_id, OLD - timedelta(days=10 * n))
    reads: list[str] = []
    for day in range(10, 14):
        client = FakeClient()
        run = _event_run(conn, client, seconds=180, now=NOW + timedelta(days=day))
        reads += [url for url in client.urls if "play-by-play" in url]
        assert run.events_year == 20252026
    assert reads
    assert [url for url in reads if url == pbp_url(2024020500)] == []
