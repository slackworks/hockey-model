"""Properties of the worklists of the event backfill (#35, #369)."""

import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from refresh_support import FakeClient
from seeding import add_game

from hockey_model.game_day import game_day_window
from hockey_model.sources.nhl_events import pbp_url
from hockey_model.store.archive import OK, Fetch, record_observation
from hockey_model.store.db import connect
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_event_backfill import (
    FIRST_READ_DAYS,
    REGULAR_SEASON_OPENS,
    event_backfill,
    past_seasons,
    unread_before_window,
)
from hockey_model.store.source_reads import NHL_PBP, NHL_SHIFTS

NOW = datetime(2026, 1, 10, 18, 0, tzinfo=UTC)
FIRST_DAY = st.dates(min_value=date(2024, 6, 1), max_value=date(2025, 12, 31))
# Distinct start hours before now, each with the fact that a good read of the game exists.
GAMES = st.lists(
    st.tuples(st.integers(0, 24 * 700), st.booleans()),
    unique_by=lambda game: game[0],
    min_size=1,
    max_size=8,
)


def _store(tmp: str, games: list[tuple[int, bool]]):
    conn = connect(Path(tmp) / "store.db")
    for number, (hours, read) in enumerate(games, start=1):
        start = NOW - timedelta(hours=hours)
        game_id = 2024020000 + number
        add_game(conn, game_id, start.isoformat(), "EDM", "LAK", season=20242025)
        if read:
            record_observation(conn, Fetch(NHL_PBP, "u", start, OK, "p:1", str(game_id)))
    conn.commit()
    return conn


def _starts(games: list[tuple[int, bool]]) -> dict[int, datetime]:
    return {
        2024020000 + number: NOW - timedelta(hours=hours)
        for number, (hours, _read) in enumerate(games, start=1)
    }


@settings(max_examples=40, deadline=None)
@given(games=GAMES, first_day=FIRST_DAY)
def test_the_worklist_holds_each_older_unread_game_once_and_newest_first(
    games: list[tuple[int, bool]], first_day: date
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = _store(tmp, games)
        run = RefreshRun(conn, FakeClient(), NOW, first_day)
        found = [game_id for game_id, _, _start in unread_before_window(run, NHL_PBP, first_day)]
        everything = [game_id for game_id, _, _start in unread_before_window(run, NHL_PBP, None)]
        conn.close()
    starts = _starts(games)
    read = {2024020000 + n for n, (_hours, was_read) in enumerate(games, start=1) if was_read}
    opens = game_day_window(first_day)[0]
    closes = NOW - timedelta(days=FIRST_READ_DAYS)
    in_range = {g for g, start in starts.items() if opens <= start < closes} - read
    assert len(found) == len(set(found))
    assert set(found) == in_range
    assert found == sorted(found, key=lambda g: starts[g], reverse=True)
    assert set(everything) == {g for g, start in starts.items() if start < closes} - read
    assert set(found) <= set(everything)


@settings(max_examples=40, deadline=None)
@given(games=GAMES, first_day=FIRST_DAY)
def test_a_backfill_asks_for_the_worklist_in_its_order_and_a_plain_refresh_for_nothing(
    games: list[tuple[int, bool]], first_day: date
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = _store(tmp, games)
        plain = FakeClient()
        event_backfill(RefreshRun(conn, plain, NOW))
        wanted = [
            game_id
            for game_id, _, _start in unread_before_window(
                RefreshRun(conn, FakeClient(), NOW), NHL_PBP, first_day
            )
        ]
        client = FakeClient()
        run = RefreshRun(conn, client, NOW, first_day)
        event_backfill(run)
        conn.close()
    assert plain.urls == []
    asked = [url for url in client.urls if "play-by-play" in url]
    assert asked == [pbp_url(game_id) for game_id in wanted]
    assert set(run.events_unread) == {NHL_PBP, NHL_SHIFTS}


SEASONS = st.lists(st.integers(2005, 2030), unique=True, min_size=1, max_size=8)
# Dates near the turn of a season: the first of July and the first of September.
JULY = st.builds(
    lambda year, days: date(year, 7, 1) + timedelta(days=days),
    st.integers(2008, 2031),
    st.integers(-70, 70),
)
SEPTEMBER = st.builds(
    lambda year, days: date(year, 9, 1) + timedelta(days=days),
    st.integers(2008, 2028),
    st.integers(-70, 70),
)
# A season year, with the number of days of the month before it opens.
EARLY = st.tuples(st.integers(2005, 2030), st.integers(1, 35))


def _opens_by(code: int) -> date:
    return date(code // 10_000, *REGULAR_SEASON_OPENS)


@settings(max_examples=150, deadline=None)
@given(years=SEASONS, first_day=SEPTEMBER, today=JULY)
def test_a_past_season_is_whole_from_the_first_day_and_is_over(
    years: list[int], first_day: date, today: date
) -> None:
    stored: dict[int, datetime] = {}
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "store.db")
        for year in years:
            code = year * 10_000 + year + 1
            started = datetime(year, 11, 1, tzinfo=UTC)
            stored[code] = started
            add_game(conn, year * 1_000_000 + 20_001, started.isoformat(), season=code)
        conn.commit()
        found = past_seasons(conn, first_day, today)
        conn.close()
    # The bound is the calendar, because a store that a later first day cuts in half holds its
    # earliest game at that day.
    wanted = {
        code
        for code in stored
        if first_day <= _opens_by(code) and date(code // 10_000 + 1, 7, 1) <= today
    }
    assert found == sorted(wanted, reverse=True)


@settings(max_examples=100, deadline=None)
@given(season=EARLY)
def test_a_regular_season_game_before_the_bound_always_drops_its_season(
    season: tuple[int, int],
) -> None:
    year, days = season
    code = year * 10_000 + year + 1
    opened_at = _opens_by(code) - timedelta(days=days)
    # Noon UTC is the same Eastern game day, so the guard compares the day that the test wrote.
    start = datetime.combine(opened_at, time(12), UTC).isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "store.db")
        add_game(conn, year * 1_000_000 + 20_001, start, season=code)
        conn.commit()
        notes: list[str] = []
        found = past_seasons(conn, _opens_by(code), date(2100, 1, 1), notes)
        conn.close()
    assert found == []
    assert len(notes) == 1
    assert str(opened_at) in notes[0] and str(_opens_by(code)) in notes[0]
