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
that is over. The sample is the games with the lowest SHA-256 of the season and the game id, so
a second run chooses the same games.
Design: docs/design/pbp-shift-dataset.md
"""

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from datetime import date, datetime, timedelta

from hockey_model.game_day import game_day_of, game_day_window
from hockey_model.game_model.seasons import season_of
from hockey_model.sources.nhl import GameRow
from hockey_model.store.reads import game_row
from hockey_model.store.refresh_context import MAX_UNIT_FAILURES, RefreshRun
from hockey_model.store.refresh_espn import EspnRead, espn_read, read_games
from hockey_model.store.refresh_events import (
    FIRST_READ_DAYS,
    NO_GOOD_READ,
    _Held,
    due_event,
    read_events,
)
from hockey_model.store.source_reads import ESPN_SUMMARY, NHL_PBP, NHL_SHIFTS
from hockey_model.store.timestamps import iso_utc, parse_iso_utc

# The first day that the event backfill reads. A game from an earlier day is outside the dataset,
# so the count of unread games starts here and can reach zero (#392).
EVENT_FIRST_DAY = date(2014, 10, 1)
# The games of a season whose ESPN summary the backfill reads.
SAMPLE_SIZE = 150
REGULAR_SEASON = 2
# The regular season ends in April, so no regular season game of a season changes once its end
# year reaches this month.
SEASON_OVER_MONTH = 7
# Every regular season from 2014-15 opens in October, so a season that starts on the first day
# of October or later is whole. `SEASON_START_MONTH` belongs to the cohorts and does not set this
# bound: it assigns a date to a season, and September is inside the season it starts (#369).
REGULAR_SEASON_OPENS = (10, 1)


def _window_start(run: RefreshRun) -> str:
    """Return the start time of the window that a plain refresh reads."""
    return iso_utc(run.now - timedelta(days=FIRST_READ_DAYS))


def unread_before_window(
    run: RefreshRun, source: str, first_day: date | None
) -> list[tuple[int, int, datetime]]:
    """Return the older final games with no good read of ``source``, newest first.

    Each row is the game id, its season from the game day that the game started, and the start
    time. A game is older when it started before the window of a plain refresh, and on the
    Eastern game day ``first_day`` or later. ``first_day`` None means ``EVENT_FIRST_DAY``: a
    game from before that day is outside the dataset, so no run reads it and no count includes
    it.
    """
    return _unread(run, source, EVENT_FIRST_DAY if first_day is None else first_day)


def _unread(run: RefreshRun, source: str, first_day: date) -> list[tuple[int, int, datetime]]:
    first = iso_utc(game_day_window(first_day)[0])
    rows = run.conn.execute(
        "SELECT g.game_id, g.start_utc FROM latest_final_games g"
        " WHERE g.start_utc >= :first AND g.start_utc < :window"
        f" AND {NO_GOOD_READ} ORDER BY g.start_utc DESC",
        {"first": first, "window": _window_start(run), "source": source},
    )
    return [
        (int(game_id), season_of(game_day_of(start)), start)
        for game_id, start in ((game_id, parse_iso_utc(start)) for game_id, start in rows)
    ]


def _rank(season: int, game_id: int) -> bytes:
    return hashlib.sha256(f"{season}:{game_id}".encode()).digest()


def _season_games(conn: sqlite3.Connection, season: int) -> list[int]:
    rows = conn.execute(
        "SELECT game_id FROM latest_final_games WHERE season = ? AND game_type = ?"
        " ORDER BY game_id",
        (season, REGULAR_SEASON),
    )
    return [int(game_id) for (game_id,) in rows]


def espn_sample(conn: sqlite3.Connection, season: int) -> list[int]:
    """Return the games of ``season`` whose ESPN summary the backfill reads.

    The sample holds the ``SAMPLE_SIZE`` regular season games with the lowest SHA-256 of the season
    and the game id, or all of them when the season has fewer. A game that joins the season
    changes the sample by one game at most, and no Python version changes it.
    """
    ids = _season_games(conn, season)
    return sorted(ids, key=lambda game_id: _rank(season, game_id))[:SAMPLE_SIZE]


def _season_opens_by(season: int) -> date:
    """Return the first day of October of the season's first year.

    The store cannot say whether it holds a season from its start. A backfill that begins in
    the middle of a season stores its first game at the first day, so the earliest stored game
    cannot answer the question (#369).
    """
    return date(season // 10_000, *REGULAR_SEASON_OPENS)


def _early_openers(conn: sqlite3.Connection) -> dict[int, date]:
    """Return the game day of the first regular season game of each season that opens early.

    A season opens in October from 2014-15 onward, but a world tour can open it in September,
    as the 2007-08 London games did. A season with such a game is left out of the sample,
    because the store may hold it from the middle.
    """
    rows = conn.execute(
        "SELECT season, MIN(start_utc) FROM latest_final_games"
        " WHERE season IS NOT NULL AND game_type = ? GROUP BY season",
        (REGULAR_SEASON,),
    )
    early: dict[int, date] = {}
    for season, start in rows:
        opened = game_day_of(parse_iso_utc(start))
        if opened < _season_opens_by(int(season)):
            early[int(season)] = opened
    return early


def _opened_early_notes(codes: list[int], early: dict[int, date]) -> list[str]:
    """Return one note for each season in ``codes`` whose regular season opened early."""
    return [
        f"{ESPN_SUMMARY}: season {code} left out of the sample, because its regular season"
        f" opened on {early[code]}, before {_season_opens_by(code)}"
        for code in codes
        if code in early
    ]


def past_seasons(
    conn: sqlite3.Connection, first_day: date, today: date, notes: list[str] | None = None
) -> list[int]:
    """Return the complete seasons that are over on ``today``, newest first.

    A season value is the two years joined, as in ``20142015``. A season that is not over gets
    a new regular season game each week, so its sample would change from one run to the next.
    A season is complete only when ``first_day`` is on or before the day its regular season
    opens, which is 1 October of its first year (`REGULAR_SEASON_OPENS`), because a season that
    the first day cuts in half may be stored from the middle. A season whose regular season
    opened before that day goes in ``notes``, so the run says which season it left out.
    """
    rows = conn.execute(
        "SELECT season FROM latest_final_games"
        " WHERE season IS NOT NULL GROUP BY season ORDER BY season DESC"
    )
    codes = [
        int(season)
        for (season,) in rows
        if date(int(season) // 10_000 + 1, SEASON_OVER_MONTH, 1) <= today
        and first_day <= _season_opens_by(int(season))
    ]
    early = _early_openers(conn)
    if notes is not None:
        notes.extend(_opened_early_notes(codes, early))
    return [code for code in codes if code not in early]


def _unread_summaries(run: RefreshRun, sample: list[int]) -> list[int]:
    """Return the games of ``sample`` with no good ESPN summary read, newest first."""
    rows = run.conn.execute(
        "SELECT g.game_id FROM latest_final_games g"
        " WHERE g.game_id IN (SELECT value FROM json_each(:sample))"
        f" AND {NO_GOOD_READ} ORDER BY g.start_utc DESC",
        {"sample": json.dumps(sample), "source": ESPN_SUMMARY},
    )
    return [int(game_id) for (game_id,) in rows]


def _sample_games(run: RefreshRun, season: int) -> list[GameRow]:
    """Return the unread summary games of the sample of ``season``, newest first."""
    sample = espn_sample(run.conn, season)
    if not sample:
        return []
    games = [game_row(run.conn, game_id) for game_id in _unread_summaries(run, sample)]
    return [game for game in games if game is not None]


def _sample_seasons(run: RefreshRun, seasons: list[int], state: EspnRead) -> None:
    """Read the sample of each season through one state, newest season first."""
    for index, season in enumerate(seasons):
        left = len(seasons) - index
        if state.failures >= MAX_UNIT_FAILURES:
            run.stop(
                f"{ESPN_SUMMARY}: stopped after {state.failures} failed reads; "
                f"{left} season(s) not tried"
            )
            return
        if run.out_of_time():
            run.stop(
                f"{ESPN_SUMMARY}: stopped, because the time ran out; {left} season(s) not tried"
            )
            run.timed_out = True
            return
        found = _sample_games(run, season)
        with run.step(ESPN_SUMMARY, f"season-{season}", len(found)):
            stopped = read_games(run, state, found)
        if stopped:
            run.notes.append(f"{ESPN_SUMMARY}: {max(0, left - 1)} later season(s) not tried")
            return


def _read_samples(run: RefreshRun, first_day: date) -> None:
    """Read the sample of each past season. A stop of one season stops the later seasons too.

    A backfill that stopped before it stored every game of its window has partial seasons, so
    their samples would change on the next run. The sample waits for the complete schedule.
    A source failure marks the backfill incomplete as well, and it leaves one season as whole
    as the schedule does, so the sample would give a stable set of games. The sample waits for
    that too, because the schedule may be the source that failed.
    One read state serves every season, so a refusing host stops the sample after
    ``MAX_UNIT_FAILURES`` requests in total, and not once for each season (#369).
    """
    if run.backfill_complete is False:
        run.notes.append(
            f"{ESPN_SUMMARY}: sample skipped, because a backfill read stopped before it read"
            " every window; the next run reads it again"
        )
        return
    seasons = past_seasons(run.conn, first_day, game_day_of(run.now), run.notes)
    state = espn_read(run, settled=True)
    _sample_seasons(run, seasons, state)
    state.finish()


def _read_backlog(run: RefreshRun) -> None:
    """Read a slice of the event backlog inside the event budget of a plain refresh (#392).

    The reads go newest first, so a run advances the newest year of the backlog and a later run
    reaches the year below it. The budget is split between the sources by turns, so a run reads
    the shift chart of the newest games too, and neither source waits for the other (#392). The
    newest due game names the year in the progress step and in ``events_year``.
    """
    waiting = {source: unread_before_window(run, source, None) for source in (NHL_PBP, NHL_SHIFTS)}
    heads = {source: _head(run, source, games) for source, games in waiting.items()}
    for source in _by_turns(heads):
        head = heads[source]
        if head is not None and run.events_year is None:
            run.events_year = head[0]
        label = "backlog" if run.events_year is None else f"year-{run.events_year}"
        with run.step(source, label, len(waiting[source])):
            read_events(run, source, [game_id for game_id, _, _ in waiting[source]], settled=True)


def _head(
    run: RefreshRun, source: str, games: list[tuple[int, int, datetime]]
) -> tuple[int, datetime] | None:
    """Return the season and start of the newest game that a read starts now.

    A known gap and a read that failed in the last day do not count, because ``read_events``
    skips them. Without this step a permanent gap at the head of one source holds the turn and
    the year for ever, on every run (#395).
    """
    gaps = run.skipped(source)
    for game_id, season, start in games:
        if not isinstance(due_event(run, source, game_id, gaps), _Held):
            return (season, start)
    return None


def _by_turns(heads: Mapping[str, tuple[int, datetime] | None]) -> list[str]:
    """Return the event sources, newest due game first.

    A source with no due game sorts last, so its step does not hold the turn. The turn follows
    the start time of the head, which is the order of the worklist. The head changes from one
    run to the next, because the read of the newest game leaves that game behind (#392).
    """
    due = {source: head for source, head in heads.items() if head is not None}
    return [
        *sorted(due, key=lambda source: due[source][1], reverse=True),
        *(source for source in heads if source not in due),
    ]


def event_backfill(run: RefreshRun) -> None:
    """Read the older games with no good read, then the ESPN sample, and count what is left.

    A backfill reads the whole backlog from its first day. A plain refresh reads a slice of it,
    newest first, inside the event budget, so the count falls without a backfill run (#392).
    Neither read makes the backfill incomplete: a game with a feed that is empty for good would
    then hold the daily prepare at exit 75 for ever.
    """
    first_day = run.backfill_from
    if first_day is not None:
        for source in (NHL_PBP, NHL_SHIFTS):
            waiting = unread_before_window(run, source, first_day)
            with run.step(source, "backfill", len(waiting)):
                read_events(run, source, [game_id for game_id, _, _ in waiting], settled=True)
        _read_samples(run, first_day)
    elif run.events_budget is not None:
        run.start_events_budget()
        _read_backlog(run)
    # The count excludes the games before the first day of this run, so a game that no run reads
    # does not hold the count above zero. A plain refresh has no first day of its own, so it
    # counts from the first day of the dataset (#392).
    run.events_unread = {
        source: len(unread_before_window(run, source, first_day))
        for source in (NHL_PBP, NHL_SHIFTS)
    }
