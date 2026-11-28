"""The event steps of a backfill: the older final games with no good read (#35, #369).

A plain refresh reads the first copy of the play-by-play and the shift chart of a final game of
the last ``FIRST_READ_DAYS`` days. A backfill reads every older final game from its first day on
that has no good read of a source, newest first, inside the time budget. A game with no good read
is a game with no ``ok`` observation that a fetch of this package wrote: an empty feed, a game
that an earlier run did not reach, and an imported game are all in the list. A known gap is not
in it, unless the run retries known gaps (``--retry-skipped``), because a gap that the backfill
read again by itself would cost one request for each gapped game on every run. The report counts
the games that stay without a read, so a game that stays out of the dataset is seen.

The backfill also reads the ESPN summary of a sample of the regular season games of each season
that is over. The sample is ``random.Random(season).sample(sorted(game_ids), SAMPLE_SIZE)``, so a
second run chooses the same games.
Design: docs/design/pbp-shift-dataset.md
"""

import random
import sqlite3
from datetime import UTC, date, datetime, time, timedelta

from hockey_model.game_day import game_day_of
from hockey_model.store.reads import game_row
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_espn import read_espn
from hockey_model.store.refresh_events import (
    FIRST_READ_DAYS,
    NO_GOOD_READ,
    read_events,
)
from hockey_model.store.source_reads import ESPN_SUMMARY, NHL_PBP, NHL_SHIFTS
from hockey_model.store.timestamps import iso_utc

# The games of a season whose ESPN summary the backfill reads.
SAMPLE_SIZE = 150
REGULAR_SEASON = 2
# The NHL regular season starts in October and the preseason in September, so a season that began
# in an earlier year than the year of this month is over.
SEASON_START_MONTH = 9


def season_start_year(day: date) -> int:
    """Return the year in which the season of ``day`` began."""
    return day.year if day.month >= SEASON_START_MONTH else day.year - 1


def _window_start(run: RefreshRun) -> str:
    """Return the start time of the window that a plain refresh reads."""
    return iso_utc(run.now - timedelta(days=FIRST_READ_DAYS))


def unread_before_window(run: RefreshRun, source: str, first_day: date) -> list[int]:
    """Return the older final games with no good read of ``source``, newest first.

    A game is older when it started on ``first_day`` or later and before the window of a plain
    refresh.
    """
    first = iso_utc(datetime.combine(first_day, time.min, tzinfo=UTC))
    rows = run.conn.execute(
        "SELECT g.game_id FROM latest_final_games g WHERE g.start_utc >= ? AND g.start_utc < ?"
        f" AND {NO_GOOD_READ} ORDER BY g.start_utc DESC",
        (first, _window_start(run), source),
    )
    return [int(game_id) for (game_id,) in rows]


def count_unread(run: RefreshRun) -> dict[str, int]:
    """Return the count of final games older than the window that have no read, by source."""
    counts: dict[str, int] = {}
    for source in (NHL_PBP, NHL_SHIFTS):
        row = run.conn.execute(
            f"SELECT COUNT(*) FROM latest_final_games g WHERE g.start_utc < ? AND {NO_GOOD_READ}",
            (_window_start(run), source),
        ).fetchone()
        counts[source] = int(row[0])
    return counts


def _season_games(conn: sqlite3.Connection, season: int) -> list[int]:
    rows = conn.execute(
        "SELECT game_id FROM latest_final_games WHERE season = ? AND game_type = ?"
        " ORDER BY game_id",
        (season, REGULAR_SEASON),
    )
    return [int(game_id) for (game_id,) in rows]


def espn_sample(conn: sqlite3.Connection, season: int) -> list[int]:
    """Return the games of ``season`` whose ESPN summary the backfill reads, oldest id first.

    The sample holds ``SAMPLE_SIZE`` regular season games, or all of them when the season has
    fewer. The same games give the same sample.
    """
    ids = _season_games(conn, season)
    return sorted(random.Random(season).sample(ids, min(SAMPLE_SIZE, len(ids))))


def past_seasons(conn: sqlite3.Connection, first_day: date, today: date) -> list[int]:
    """Return the seasons from the one of ``first_day`` that ended before ``today``, newest first.

    A season value is the two years joined, as in ``20142015``. A season that has not ended gets
    a new game each week, so its sample would change from one run to the next.
    """
    first, current = season_start_year(first_day), season_start_year(today)
    rows = conn.execute("SELECT DISTINCT season FROM latest_final_games ORDER BY season DESC")
    return [int(s) for (s,) in rows if s is not None and first <= int(s) // 10_000 < current]


def _unread_summaries(run: RefreshRun, sample: list[int]) -> list[int]:
    """Return the games of ``sample`` with no good ESPN summary read, newest first."""
    marks = ",".join("?" for _ in sample)
    rows = run.conn.execute(
        f"SELECT g.game_id FROM latest_final_games g WHERE g.game_id IN ({marks})"  # noqa: S608
        f" AND {NO_GOOD_READ} ORDER BY g.start_utc DESC",
        (*sample, ESPN_SUMMARY),
    )
    return [int(game_id) for (game_id,) in rows]


def _read_samples(run: RefreshRun, first_day: date) -> None:
    """Read the sample of each past season. A stop of one season stops the later seasons too."""
    seasons = past_seasons(run.conn, first_day, game_day_of(run.now))
    for index, season in enumerate(seasons):
        left = len(seasons) - index
        if run.out_of_time():
            run.stop(
                f"{ESPN_SUMMARY}: stopped, because the time ran out; {left} season(s) not tried"
            )
            run.timed_out = True
            return
        sample = espn_sample(run.conn, season)
        games = [game_row(run.conn, g) for g in _unread_summaries(run, sample)] if sample else []
        found = [game for game in games if game is not None]
        with run.step(ESPN_SUMMARY, f"season-{season}", len(found)):
            stopped = read_espn(run, found, settled=True)
        if stopped:
            run.notes.append(f"{ESPN_SUMMARY}: {left - 1} later season(s) not tried")
            return


def event_backfill(run: RefreshRun) -> None:
    """Read the older games with no good read, then the ESPN sample, and count what is left.

    A plain refresh only counts. The count never makes the backfill incomplete: a game with a
    feed that is empty for good would then hold the daily prepare at exit 75 for ever.
    """
    first_day = run.backfill_from
    if first_day is not None:
        for source in (NHL_PBP, NHL_SHIFTS):
            waiting = unread_before_window(run, source, first_day)
            with run.step(source, "backfill", len(waiting)):
                read_events(run, source, waiting, settled=True)
        _read_samples(run, first_day)
    run.events_unread = count_unread(run)
    if first_day is not None:
        for source, left in run.events_unread.items():
            run.notes.append(
                f"backfill: {left} final game(s) older than {FIRST_READ_DAYS} days have no good "
                f"read of {source}"
            )
