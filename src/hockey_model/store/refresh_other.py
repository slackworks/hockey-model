"""The MoneyPuck, ESPN, and Daily Faceoff steps of a refresh."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from hockey_model import progress as progress_log
from hockey_model.game_day import game_day_of
from hockey_model.game_model.seasons import SEASON_START_MONTH, season_code, season_start_year
from hockey_model.sources.daily_faceoff import PARSER as DAILY_FACEOFF_PARSER
from hockey_model.sources.daily_faceoff import STARTERS_URL, fetch_starters
from hockey_model.sources.errors import SourceError
from hockey_model.sources.espn import (
    ESPN_BASE,
    INJURIES_PARSER,
    SCOREBOARD_PARSER,
    fetch_injuries,
    fetch_scoreboard,
)
from hockey_model.sources.http import HttpClient
from hockey_model.sources.moneypuck import (
    FIRST_SEASON,
    GOALIE_PARSER,
    MONEYPUCK_CREDIT,
    REFRESH_AFTER,
    TEAM_GAMES_URL,
    TEAM_PARSER,
    fetch_goalie_games,
    fetch_team_games,
    goalie_games_url,
)
from hockey_model.sources.starters import StarterRead
from hockey_model.store.espn_writes import write_injury_reads
from hockey_model.store.moneypuck_gaps import unmatched_moneypuck
from hockey_model.store.moneypuck_writes import (
    write_goalie_games,
    write_team_games,
)
from hockey_model.store.recording import Reading
from hockey_model.store.refresh_context import MAX_UNIT_FAILURES, RefreshRun
from hockey_model.store.source_reads import (
    DAILY_FACEOFF,
    ESPN_INJURIES,
    ESPN_STARTERS,
    MONEYPUCK,
    last_ok_read,
)
from hockey_model.store.starter_writes import write_starter_reads

_UNMATCHED_SHOWN = 5


def _stale(run: RefreshRun, url: str) -> bool:
    if run.reread_moneypuck:
        return True
    last = last_ok_read(run.conn, MONEYPUCK, url)
    return last is None or run.now - last >= REFRESH_AFTER


def _goalie_file_stale(run: RefreshRun, season: int, current: int) -> bool:
    """Return True when the goalie file of ``season`` needs a read.

    The file of the current season is read again after a week. The file of a finished
    season is read once, and that read must come after the season ended, so a read from
    the middle of the season does not leave the last weeks and the playoffs missing.
    """
    url = goalie_games_url(season)
    if season == current:
        return _stale(run, url)
    last = last_ok_read(run.conn, MONEYPUCK, url)
    season_over = datetime(season + 1, SEASON_START_MONTH, 1, tzinfo=UTC)
    return last is None or last < season_over


def _note_credit(run: RefreshRun, rows_written: int) -> int:
    if rows_written and MONEYPUCK_CREDIT not in run.credits:
        run.credits.append(MONEYPUCK_CREDIT)
    return rows_written


def _stop_for_time(run: RefreshRun, unit: str, tried: int) -> bool:
    """Return True, with a note, once the time budget is spent and a file was tried.

    A download that has begun cannot stop, so the check comes before each file. The first file
    of a run is always tried, so a run that the NHL steps left no time still makes progress.
    ``tried`` counts files that were read, so a run of failed files can pass the deadline by
    at most MAX_UNIT_FAILURES files.
    A backfill that reached this step is not complete while a file is waiting.
    """
    if tried == 0 or not run.out_of_time():
        return False
    run.stop(f"{MONEYPUCK}: stopped before {unit}, because the time ran out")
    run.timed_out = True
    _mark_incomplete(run)
    return True


def _mark_incomplete(run: RefreshRun) -> None:
    """Say that a backfill stopped before it read every file."""
    if run.backfill_complete:
        run.backfill_complete = False


def _note_gaps(run: RefreshRun) -> frozenset[str]:
    """Return the MoneyPuck files that earlier reads left as known gaps, and note them.

    The team file is a gap like any other file. A gap is still reported as stale by
    ``stale_sources`` while the file is current, so skipping it stays visible.
    """
    gaps = run.skipped(MONEYPUCK)
    if gaps:
        run.notes.append(
            f"{MONEYPUCK}: {len(gaps)} files skipped after repeated failed reads; "
            "retry with --retry-skipped"
        )
    return gaps


def _unpublished_goalie_file(
    run: RefreshRun, season: int, current: int, failure: Exception
) -> str | None:
    """Return a note when a 404 for the new season's goalie file is expected, else ``None``.

    MoneyPuck publishes the file after the season starts. A 404 before the store holds any final
    game of that season is no failure, so it adds no error and no known gap (#70).
    """
    if season != current or not isinstance(failure, SourceError) or failure.status != 404:
        return None
    if run.conn.execute(
        "SELECT 1 FROM latest_final_games WHERE season = ? AND game_type IN (2, 3) LIMIT 1",
        (season_code(season),),
    ).fetchone():
        return None
    run.unpublished += 1
    return (
        f"{MONEYPUCK}: the goalie file of season {season} is not published yet, and the store "
        "holds no final game of that season; the next refresh reads it again"
    )


def moneypuck(run: RefreshRun) -> None:
    """Read the team file and each goalie file that is missing or, for the team file and the
    current season, older than a week. A finished season is read once."""
    current = season_start_year(game_day_of(run.now))
    tried = 0
    gaps = _note_gaps(run)
    if _stale(run, TEAM_GAMES_URL) and TEAM_GAMES_URL not in gaps:
        # Only a file that was read counts, so a failing team file does not hold back the rest.
        # The team file changes daily and is large, so its rows are kept and its bytes are not.
        tried += run.attempt(
            MONEYPUCK,
            TEAM_GAMES_URL,
            lambda stamp: _note_credit(
                run, write_team_games(run.conn, fetch_team_games(run.client), stamp)
            ),
            Reading(TEAM_PARSER, keep_body=False),
        )
    seasons = current - FIRST_SEASON + 1
    with run.step("moneypuck", "goalie-files", seasons):
        failures = 0
        for season in range(FIRST_SEASON, current + 1):
            progress_log.advance()
            url = goalie_games_url(season)
            if url in gaps:
                continue
            if failures >= MAX_UNIT_FAILURES:
                run.stop(f"{MONEYPUCK}: stopped after {failures} failed files; the rest not tried")
                _mark_incomplete(run)
                break
            if not _goalie_file_stale(run, season, current):
                continue
            if _stop_for_time(run, f"the goalie file of season {season}", tried):
                break

            def unit(stamp: datetime, season: int = season) -> int:
                rows = fetch_goalie_games(run.client, season)
                return _note_credit(run, write_goalie_games(run.conn, rows, stamp))

            before = run.unpublished
            ok = run.attempt(
                MONEYPUCK,
                url,
                unit,
                Reading(
                    GOALIE_PARSER,
                    lambda exc, season=season: _unpublished_goalie_file(run, season, current, exc),
                ),
            )
            tried += ok
            # A file that MoneyPuck has not published yet says nothing about the host, so it
            # keeps the count.
            pending = run.unpublished > before
            failures = failures if pending else (0 if ok else failures + 1)
    _note_unmatched(run)


def _note_unmatched(run: RefreshRun) -> None:
    """Note the MoneyPuck rows that the form readers skip, once the files are read."""
    counts = unmatched_moneypuck(run.conn)
    if counts.team_unknown or counts.goalie_unknown:
        run.notes.append(counts.unknown_note())
    if counts.team_not_final or counts.goalie_not_final:
        run.notes.append(counts.pending_note())


def _write_starters(run: RefreshRun, source: str, reads: list[StarterRead], stamp: datetime) -> int:
    result = write_starter_reads(run.conn, reads, stamp)
    if result.unmatched:
        shown = ", ".join(result.unmatched[:_UNMATCHED_SHOWN])
        run.notes.append(
            f"{source}: {len(result.unmatched)} goalie reads matched no stored game ({shown})"
        )
    return result.written


def _attempt_live(
    run: RefreshRun,
    source: str,
    url: str,
    unit: Callable[[datetime], int],
    reading: Reading,
) -> bool:
    """Read a live feed, and hide a failure that repeats a known gap. Return True when it wrote.

    A live feed is one URL with no dated alternative, so a blocked host would stop every run
    (#276). The read still happens while the URL is a gap, because the skip records no read and
    the gap would never clear on its own. One good read heals it with nobody involved. A failure
    on a URL that is not yet a gap still counts, so one outage still fails the run. Each run
    costs one request to a host that refuses us.

    ``stale_sources`` still names the feed, because it counts a failed single feed at any age.
    """
    was_gap = url in run.skipped(source)
    errors_before = len(run.errors)
    if run.attempt(source, url, unit, reading):
        return True
    if not was_gap:
        return False
    # Drop the errors that this read added, and keep every earlier one.
    del run.errors[errors_before:]
    run.notes.append(f"{source}: still failing after repeated failed reads; not an error")
    return False


def _read_statuses(
    run: RefreshRun,
    source: str,
    url: str,
    reading: Reading,
    read: Callable[[HttpClient, list[str], datetime], int],
) -> None:
    """Read one live feed, and report each status that this code does not name.

    A note describes a read that the store accepted. A read that rolled back reports its error
    instead, so the report never states the status of rows that were not stored.
    """
    notes: list[str] = []

    def unit(stamp: datetime) -> int:
        return read(run.client, notes, stamp)

    if _attempt_live(run, source, url, unit, reading):
        run.notes.extend(notes)


# The ESPN and Daily Faceoff reads ignore the time budget on purpose. Each is one small request,
# and the live goalie reads must run even when a backfill spent its time (#136).
def espn_starters(run: RefreshRun) -> None:
    """Read the ESPN probable goalies for today and tomorrow, as game days in Eastern time."""
    today = game_day_of(run.now)
    days: list[date] = [today, today + timedelta(days=1)]
    # The record keeps this URL with no query, so both days share one gap key.
    url = f"{ESPN_BASE}/scoreboard"

    def read(client: HttpClient, notes: list[str], stamp: datetime) -> int:
        boards = [fetch_scoreboard(client, day, notes) for day in days]
        # A side that names no goalie stores its read too, so a dropped goalie leaves a row.
        reads = [read for board in boards for read in (*board.starters, *board.names_none)]
        return _write_starters(run, ESPN_STARTERS, reads, stamp)

    _read_statuses(run, ESPN_STARTERS, url, Reading(SCOREBOARD_PARSER), read)


def espn_injuries(run: RefreshRun) -> None:
    """Read the current ESPN injury list, and report any status that this code does not name."""

    def read(client: HttpClient, notes: list[str], stamp: datetime) -> int:
        reads = fetch_injuries(client, notes)
        return write_injury_reads(run.conn, reads, stamp)

    _read_statuses(run, ESPN_INJURIES, f"{ESPN_BASE}/injuries", Reading(INJURIES_PARSER), read)


def daily_faceoff(run: RefreshRun) -> None:
    """Read the Daily Faceoff starters, and name each status that this code does not know."""

    def read(client: HttpClient, notes: list[str], stamp: datetime) -> int:
        reads = fetch_starters(client, notes)
        return _write_starters(run, DAILY_FACEOFF, reads, stamp)

    _read_statuses(run, DAILY_FACEOFF, STARTERS_URL, Reading(DAILY_FACEOFF_PARSER), read)
