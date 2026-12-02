"""The NHL steps of a refresh: score days, then boxscores."""

import sqlite3
from collections.abc import Callable, Collection, Sequence
from datetime import date, datetime, timedelta
from typing import NamedTuple

from hockey_model import progress as progress_log
from hockey_model.game_day import game_day_of, game_day_window
from hockey_model.sources.nhl import (
    BOXSCORE_PARSER,
    FINAL_STATES,
    SCORE_PARSER,
    BoxscoreRows,
    boxscore_url,
    fetch_boxscore,
    fetch_score_day,
    score_day_url,
)
from hockey_model.sources.shape_errors import SourceParseError
from hockey_model.store.boxscore_revisions import record_revision
from hockey_model.store.db import StoreError
from hockey_model.store.event_unit import pending_note
from hockey_model.store.nhl_writes import game_is_missing_boxscore, write_boxscore, write_games
from hockey_model.store.reads import game_row, unresolved_games
from hockey_model.store.recording import Reading
from hockey_model.store.refresh_context import MAX_UNIT_FAILURES, RefreshRun
from hockey_model.store.source_reads import (
    BOXSCORES,
    SCORES,
    failed_since,
    failed_urls,
    last_ok_read,
    newest_read,
)
from hockey_model.store.sql_text import placeholders
from hockey_model.store.timestamps import parse_iso_utc

# A day is complete when a read came this long after the Eastern game day closed. The close is
# 05:00 UTC in winter and 04:00 UTC in summer, so this margin gives 12:00 UTC and 11:00 UTC. The
# latest NHL game of a day ends before both.
DAY_COMPLETE_AFTER_CLOSE = timedelta(hours=7)
# Without a stored game or a backfill date, a refresh starts this far back.
DEFAULT_LOOKBACK = timedelta(days=7)
# A refresh starts this long before the newest final game, to catch a game that was in progress.
OVERLAP = timedelta(days=1)
# A boxscore that failed to read is tried again after this long. Until then the next game
# goes first, so one bad game does not block the rest.
RETRY_FAILED_AFTER = timedelta(days=1)
# Days ahead of today that a refresh reads, for the schedule.
SCHEDULE_DAYS_AHEAD = 2
# A daily run completes the days that closed since the last run. A read of a day or a game
# this close to today is an arrival, so it does not count as progress through the backlog.
BACKLOG_BEFORE = timedelta(days=2)
# A score day whose newest read failed is read again by every refresh in this window. A day
# that stays broken for longer, such as a preseason day, is left to the report of its first
# failure so that it does not fail every refresh for good.
FAILED_DAY_RETRY_WINDOW = timedelta(days=30)
# A game that started this long ago and has no final read is unresolved. A successful read of
# its day is not proof that the game finished: it can be suspended, moved, or still unknown.
# A game-age rule, not a day rule. It is independent of DAY_COMPLETE_AFTER_CLOSE, so editing one
# does not change the other.
UNRESOLVED_AFTER = timedelta(hours=36)
# An unresolved game's day is read again after this long, and after the longer wait once the
# game is old, so a game that never resolves does not cost a request on every refresh.
UNRESOLVED_RETRY_AFTER = timedelta(days=1)
UNRESOLVED_OLD_AFTER = timedelta(days=14)
UNRESOLVED_OLD_RETRY_AFTER = timedelta(days=7)
# At most this many unresolved days are read again in one refresh, oldest first.
MAX_UNRESOLVED_DAYS = 10
# At most this many boxscores are read again in one refresh, the oldest due first.
MAX_REVISITS = 100


def _day_of(url: str) -> date:
    """Return the day that a score URL reads."""
    try:
        return date.fromisoformat(url.rsplit("/", 1)[1])
    except ValueError as exc:
        raise StoreError(
            f"source_reads holds {url!r} for {SCORES}, which is not a score day"
        ) from exc


def _failed_days(run: RefreshRun) -> list[date]:
    """Return the recent score days whose newest read failed, except the known gaps."""
    oldest = game_day_of(run.now - FAILED_DAY_RETRY_WINDOW)
    skipped = run.skipped(SCORES)
    days = (_day_of(url) for url in failed_urls(run.conn, SCORES) if url not in skipped)
    return [day for day in days if day >= oldest]


def _first_day(run: RefreshRun) -> date:
    if run.backfill_from is not None:
        return run.backfill_from
    marks = placeholders(FINAL_STATES)
    (newest,) = run.conn.execute(
        f"SELECT MAX(start_utc) FROM games WHERE state IN ({marks})", sorted(FINAL_STATES)
    ).fetchone()
    if newest is None:
        return game_day_of(run.now - DEFAULT_LOOKBACK)
    return min([game_day_of(parse_iso_utc(newest) - OVERLAP), *_failed_days(run)])


def day_is_complete(day: date, last: datetime | None) -> bool:
    """Return True when ``last``, the newest good read of ``day``, came after the day closed."""
    _, closes = game_day_window(day)
    return last is not None and last >= closes + DAY_COMPLETE_AFTER_CLOSE


def _day_complete(run: RefreshRun, day: date) -> bool:
    return day_is_complete(day, last_ok_read(run.conn, SCORES, score_day_url(day)))


def _unresolved_games(run: RefreshRun) -> list[tuple[int, datetime]]:
    """Return ``(game_id, start)`` of each game whose newest read is not final, oldest first.

    A game counts once it started more than ``UNRESOLVED_AFTER`` ago. A game that is still
    to come, or on today's slate, is covered by the normal window.
    """
    found = unresolved_games(run.conn, run.now - UNRESOLVED_AFTER)
    return [(game_id, start) for game_id, _, _, start in found]


def _unresolved_on(run: RefreshRun, day: date) -> int:
    """Return how many games of ``day`` started long enough ago and are still not final."""
    return sum(game_day_of(start) == day for _, start in _unresolved_games(run))


def _read_finished(run: RefreshRun, day: date, was_complete: bool, open_before: int) -> bool:
    """Return True when the read that just ended finished ``day``.

    A read finishes a day that it made complete. It also finishes a due day when it resolved a
    game: ``open_before`` counted the unresolved games before the read. The next run then has
    fewer due games. An open day is read again, and so is a due day whose games stay open.
    """
    if not was_complete and _day_complete(run, day):
        return True
    return _unresolved_on(run, day) < open_before


def _unresolved_days_due(run: RefreshRun, games: list[tuple[int, datetime]]) -> list[date]:
    """Return the score days to read again for unresolved games, oldest first and bounded.

    A day left out by the bound is named in the report, so a backlog of unresolved days is
    visible rather than silent. The next refresh reads the rest.
    """
    due: list[date] = []
    gaps = run.skipped(SCORES)
    for _, start in games:
        day = game_day_of(start)
        # A known gap is not read, so it must not use one of the slots of the bound.
        if day in due or score_day_url(day) in gaps:
            continue
        wait = (
            UNRESOLVED_OLD_RETRY_AFTER
            if run.now - start >= UNRESOLVED_OLD_AFTER
            else UNRESOLVED_RETRY_AFTER
        )
        last = newest_read(run.conn, SCORES, score_day_url(day))
        if last is None or run.now - last >= wait:
            due.append(day)
    if len(due) > MAX_UNRESOLVED_DAYS:
        run.notes.append(
            f"{SCORES}: {len(due) - MAX_UNRESOLVED_DAYS} unresolved day(s) wait for the next "
            f"refresh; this run reads at most {MAX_UNRESOLVED_DAYS}"
        )
    return due[:MAX_UNRESOLVED_DAYS]


def describe(items: list[str], shown: int = 5) -> str:
    """Name the first few items of a list, and count the rest."""
    names = ", ".join(items[:shown])
    return names if len(items) <= shown else f"{names} and {len(items) - shown} more"


def note_unresolved(run: RefreshRun, games: list[tuple[int, datetime]]) -> None:
    """Name the games that are still not final long after their start."""
    if not games:
        return
    names = describe([str(game_id) for game_id, _ in games])
    run.notes.append(
        f"{SCORES}: {len(games)} game(s) are not final long after their start "
        f"({names}); each is read again after a wait"
    )


class ReadResult(NamedTuple):
    """How a read of days or games ended."""

    clean: bool  # every unit is read, or is a known gap
    stopped: bool  # the read quit early: three failures in a row, or the time ran out
    progress: int = 0  # older units that this read finished for good: the backlog, not arrivals
    finished: int = 0  # units of any age that this read finished for good
    timed_out: bool = False  # set only when the time budget ran out


def _timed_out(run: RefreshRun, progress: int, finished: int) -> ReadResult:
    """Return the result of a read that the time budget stopped, and mark the run."""
    run.timed_out = True
    return ReadResult(False, True, progress, finished, timed_out=True)


def score_gaps(run: RefreshRun) -> set[date]:
    """Return the score days that failed in every recent read, and note them in the report."""
    skipped = sorted(_day_of(url) for url in run.skipped(SCORES))
    if skipped:
        names = describe([day.isoformat() for day in skipped])
        run.notes.append(f"{SCORES}: skipped {names}, which failed in every read")
    return set(skipped)


def plan_unresolved(run: RefreshRun) -> tuple[list[tuple[int, datetime]], list[date]]:
    """Return the unresolved games, and the score days to read again because of them."""
    unresolved = _unresolved_games(run)
    return unresolved, _unresolved_days_due(run, unresolved)


def read_days(
    run: RefreshRun,
    worklist: Sequence[date],
    gaps: set[date],
    due: Sequence[date] = (),
    backlog_before: date | None = None,
) -> ReadResult:
    """Read each score day of ``worklist``, in order.

    A day that was read after it ended is complete and is not read again, unless it is in
    ``due``. A day in ``gaps`` is a known gap, so it counts as read. The read stops when three
    days in a row fail or the time budget is spent. A read finishes a day when it made the
    day complete, or when it resolved a game of a due day. A finished day counts as
    progress when it is before ``backlog_before``, or when ``backlog_before`` is None.
    """
    failures = 0
    progress = 0
    finished = 0
    clean = True
    for index, day in enumerate(worklist):
        if failures >= MAX_UNIT_FAILURES:
            left = len(worklist) - index
            run.stop(f"{SCORES}: stopped after {failures} failed days; {left} not tried")
            return ReadResult(clean=False, stopped=True, progress=progress, finished=finished)
        if day in gaps or (day not in due and _day_complete(run, day)):
            failures = 0
            progress_log.advance()
            continue
        if run.out_of_time():
            run.stop(f"{SCORES}: stopped at {day.isoformat()}, because the time ran out")
            return _timed_out(run, progress, finished)

        notes: list[str] = []

        def unit(stamp: datetime, current: date = day, found: list[str] = notes) -> int:
            return write_games(run.conn, fetch_score_day(run.client, current, found), stamp)

        is_due = day in due
        open_before = _unresolved_on(run, day) if is_due else 0
        before = (is_due and _day_complete(run, day), open_before)
        ok = run.attempt(SCORES, score_day_url(day), unit, Reading(SCORE_PARSER))
        if ok:
            # The note describes a read that the store accepted, so a rolled-back day adds none.
            run.notes.extend(notes)
        failures = 0 if ok else failures + 1
        clean = clean and ok
        if ok and _read_finished(run, day, *before):
            finished += 1
            progress += backlog_before is None or day < backlog_before
        progress_log.advance()
    return ReadResult(clean, False, progress, finished)


def score_days(run: RefreshRun) -> None:
    """Read each score day from the first day through the schedule horizon.

    A day that was read after it ended is complete and is not read again. A day with an
    unresolved game is read again after a wait, even when newer games are final.
    """
    last_day = game_day_of(run.now) + timedelta(days=SCHEDULE_DAYS_AHEAD)
    first = _first_day(run)
    unresolved, due = plan_unresolved(run)
    window = (first + timedelta(days=n) for n in range((last_day - first).days + 1))
    worklist = sorted({*due, *window})
    with run.step("score-days", f"{first}..{last_day}", len(worklist)):
        read_days(run, worklist, score_gaps(run), due)
    note_unresolved(run, unresolved)


def check_boxscore_identity(conn: sqlite3.Connection, game_id: int, rows: BoxscoreRows) -> None:
    """Raise unless the boxscore names the stored game's teams, home and away as stored.

    A reversed pair is a different game, so it is never read as equal. The check runs before
    any row is written.
    """
    stored = game_row(conn, game_id)
    if stored is None:
        raise SourceParseError(
            "nhl",
            f"boxscore for game {game_id} has no stored game to match; read the score day first",
        )
    if (rows.home, rows.away) != (stored.home, stored.away):
        raise SourceParseError(
            "nhl",
            f"boxscore for game {game_id} names {rows.away} at {rows.home}, but the stored game "
            f"is {stored.away} at {stored.home}",
        )


def _note_boxscore_gaps(run: RefreshRun, skipped: int, unresolved: list[str]) -> None:
    """Note the games that a boxscore read left aside or left still missing."""
    if skipped:
        run.notes.append(
            f"{BOXSCORES}: {skipped} skipped, because the last read failed a day ago or less"
        )
    if unresolved:
        run.notes.append(
            f"{BOXSCORES}: {describe(unresolved)} written but still listed as missing; "
            "check the team codes and the goalie rows of the boxscore"
        )


def _after_read(run: RefreshRun, game_id: int, unresolved: list[str]) -> bool:
    """Record a good boxscore read, and return True when the game now has its boxscore.

    A read that leaves the game missing is not finished, and it is not a failure: the game
    stays in the worklist (see #130), and a note names it.
    """
    run.boxscores_read.add(game_id)
    if game_is_missing_boxscore(run.conn, game_id):
        unresolved.append(str(game_id))
        return False
    return True


def _boxscore_worklist(run: RefreshRun, game_ids: list[int]) -> list[int]:
    """Return the games to read: not a known gap, and not already read in this refresh.

    One game gets one good read in a refresh, even when two windows list it.
    """
    gaps = run.skipped(BOXSCORES)
    if gaps:
        run.notes.append(f"{BOXSCORES}: {len(gaps)} games skipped, because every read failed")
    unique = [g for g in dict.fromkeys(game_ids) if g not in run.boxscores_read]
    return [g for g in unique if boxscore_url(g) not in gaps]


def _boxscore_unit(
    run: RefreshRun, game_id: int, *, settled: bool = False
) -> tuple[Callable[[datetime], int], Reading]:
    """Return the unit that reads one boxscore, and how its bytes are archived and versioned.

    The unit writes the first-final rows. The reading then writes the revision, once the
    observation that holds the bytes has an id. ``settled`` is True for a game that ended long
    ago: a boxscore that the feed never finalises then becomes a known gap, so it stops holding
    the read.
    """
    held: BoxscoreRows | None = None

    def unit(stamp: datetime) -> int:
        nonlocal held
        held = fetch_boxscore(run.client, game_id)
        check_boxscore_identity(run.conn, game_id, held)
        write_boxscore(run.conn, game_id, held, stamp)
        return 1

    def derive(conn: sqlite3.Connection, obs_id: int) -> None:
        if held is None:
            raise StoreError(
                f"derive boxscore {game_id}: the unit ended with no parsed rows; "
                "the derive hook runs only after a good unit"
            )
        record_revision(conn, game_id, held, obs_id)
        run.reconcile_in_unit(game_id)

    def not_finalised(failure: Exception) -> str | None:
        """Say that a boxscore is not complete yet. Such a read never counts as a gap."""
        return pending_note(run, BOXSCORES, game_id, failure, settled=settled)

    return unit, Reading(
        BOXSCORE_PARSER, expected_absence=not_finalised, derive=derive, settled=settled
    )


def read_boxscores(
    run: RefreshRun,
    game_ids: list[int],
    recent: Collection[int] = (),
    *,
    settled: bool = False,
) -> ReadResult:
    """Read the boxscore of each game in ``game_ids``. Each game is its own unit.

    The result is clean when every game that is not a known gap now has its boxscore. A game
    that the feed has not finalised yet is not a gap, so it leaves the read clean. A game in
    ``recent`` is an arrival, so its read is not progress. With ``settled``, a game that is not
    an arrival is old, so a boxscore that the feed never finalises becomes a known gap and does
    not hold the read clean for ever.
    """
    arrivals = set(recent)
    failures = 0
    skipped = 0
    progress = 0
    finished = 0
    clean = True
    unresolved: list[str] = []
    waiting = _boxscore_worklist(run, game_ids)
    for index, game_id in enumerate(waiting):
        if failures >= MAX_UNIT_FAILURES:
            left = len(waiting) - index
            run.stop(f"{BOXSCORES}: stopped after {failures} failed reads; {left} not tried")
            return ReadResult(clean=False, stopped=True, progress=progress, finished=finished)
        if run.out_of_time():
            left = len(waiting) - index
            run.stop(f"{BOXSCORES}: stopped, because the time ran out; {left} not tried")
            return _timed_out(run, progress, finished)
        url = boxscore_url(game_id)
        if not run.retry_failed and failed_since(
            run.conn, BOXSCORES, url, run.now - RETRY_FAILED_AFTER
        ):
            skipped += 1
            clean = False
            progress_log.advance()
            continue

        late = settled and game_id not in arrivals
        unit, reading = _boxscore_unit(run, game_id, settled=late)
        before = run.unpublished
        ok = run.attempt(BOXSCORES, url, unit, reading)
        # A boxscore that the feed has not finalised yet says nothing about the host, so it keeps
        # the count. It is not a gap either, so it leaves the read clean and the next refresh
        # fills it. A game that ended long ago is the exception: the feed may never finalise it,
        # so its pending read is a failed read, and two of them make a known gap.
        pending = run.unpublished > before and not late
        failures = failures if pending else (0 if ok else failures + 1)
        clean = clean and (ok or pending)
        if ok and _after_read(run, game_id, unresolved):
            finished += 1
            progress += game_id not in recent
        progress_log.advance()
    _note_boxscore_gaps(run, skipped, unresolved)
    return ReadResult(clean, False, progress, finished)
