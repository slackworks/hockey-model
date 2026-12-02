"""The ESPN summary step of a refresh: skater time on ice of final games (#35, #367).

A game needs the ESPN event id. An earlier read of the summary of the game names it. Otherwise
the scoreboard of its day lists it, and one read of that scoreboard serves every game of the day.
A scoreboard that the store read a day ago or less is not read again. Each summary is one unit
that writes its rows and then reconciles the game, and a refused summary reconciles it too, so
check 6 sees the refusal.
Design: docs/design/pbp-shift-dataset.md
"""

from collections.abc import Sequence
from datetime import date, timedelta
from functools import partial

from hockey_model import progress as progress_log
from hockey_model.game_day import game_day_of
from hockey_model.sources.errors import SourceError
from hockey_model.sources.espn_events import (
    EVENTS_PARSER,
    EspnEvent,
    fetch_scoreboard_events,
    scoreboard_url,
)
from hockey_model.sources.espn_summary import SUMMARY_PARSER, fetch_summary, summary_url
from hockey_model.sources.http import HttpClient
from hockey_model.sources.nhl import GameRow
from hockey_model.sources.shape_errors import SourceShapeError
from hockey_model.store.boxscore_revisit import REVISIT_AFTER_DAYS, reads_due
from hockey_model.store.db import StoreError
from hockey_model.store.espn_match import match_event
from hockey_model.store.espn_stored import prior_event_id, stored_board
from hockey_model.store.event_unit import Writer, event_unit, must_stop
from hockey_model.store.event_writes import write_espn
from hockey_model.store.reads import game_row
from hockey_model.store.recording import Reading
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_events import games_missing_events, note_skips
from hockey_model.store.refresh_nhl import RETRY_FAILED_AFTER, describe
from hockey_model.store.refresh_revisit import revisit_reads
from hockey_model.store.source_reads import (
    ESPN_EVENTS,
    ESPN_SUMMARY,
    failed_since,
    record_failed_read,
)

# Why a day has no scoreboard: its URL is a known gap, its last read failed a day ago or less,
# or this read failed.
GAP, WAIT, FAILED = "gap", "wait", "failed"
Board = list[EspnEvent] | str

# A stored scoreboard answers for a day this long. A game that the scoreboard does not list, and
# a summary that is not published yet, then cost one scoreboard request a day, not one a refresh.
BOARD_REUSE = timedelta(days=1)


def _fetch(event_id: str, game_id: int, client: HttpClient) -> Writer:
    rows = fetch_summary(client, event_id)
    return lambda conn, obs_id: write_espn(conn, obs_id, game_id, rows)


def unmatch_url(game_id: int) -> str:
    """Return the URL of the failed read of a game that no ESPN scoreboard lists.

    The URL holds no summary request, so ``prior_event_id`` never reads it as one. It names the
    game instead, so the known-gap rule has one URL for each unmatched game.
    """
    return f"{ESPN_SUMMARY}://game/{game_id}/no-event"


class EspnRead:
    """The state of one read of ESPN summaries: the scoreboards read so far and the failures."""

    def __init__(self, run: RefreshRun, *, settled: bool = False) -> None:
        self.run = run
        # True when a game that no scoreboard lists is a game with a gap, not a wait (#369).
        self.settled = settled
        self.gaps = run.skipped(ESPN_SUMMARY) | run.skipped(ESPN_EVENTS)
        self.boards: dict[date, Board] = {}
        self.unmatched: list[int] = []
        self.skipped = {GAP: 0, WAIT: 0}
        self.failures = 0
        # The days whose scoreboard this read took from the store. A stored board does not answer
        # again today, so a game that it does not list waits for the next run.
        self.stored_days: set[date] = set()

    def read(self, game: GameRow) -> None:
        """Read the summary of one game. The store names the event, or the scoreboard does."""
        known = prior_event_id(self.run.conn, game.game_id)
        if known is not None:
            self._summary(game.game_id, known)
            return
        if unmatch_url(game.game_id) in self.gaps:
            self.skipped[GAP] += 1
            return
        day = game_day_of(game.start)
        if day not in self.boards:
            self.boards[day] = self._scoreboard(day)
        board = self.boards[day]
        if isinstance(board, str):
            self.skipped[board] = self.skipped.get(board, 0) + 1
            return
        try:
            event = match_event(game, board)
        except (StoreError, SourceShapeError) as exc:
            self.run.notes.append(f"{ESPN_SUMMARY}: game {game.game_id}: {exc}")
            return
        if event is None:
            self.unmatched.append(game.game_id)
            self._settle(game, day)
        else:
            self._summary(game.game_id, event.event_id)

    def _settle(self, game: GameRow, day: date) -> None:
        """Store a missed read of an old game, so two misses a day apart make a known gap.

        An old game that the scoreboard does not list never gains a summary, and the store keeps
        no read that says so. Without a failed read here, the game costs one scoreboard request
        on every daily backfill for ever, because the wait after a failed read never starts.
        A stored scoreboard does not answer again today, so only a board that this read fetched
        counts: otherwise two runs of one day close the gap.
        """
        if not self.settled or day in self.stored_days:
            return
        url = unmatch_url(game.game_id)
        failure = SourceError(ESPN_SUMMARY, url, "no ESPN event on the scoreboard of its day")
        with self.run.conn:
            record_failed_read(self.run.conn, ESPN_SUMMARY, url, self.run.stamp(), failure)

    def _scoreboard(self, day: date) -> Board:
        """Read the scoreboard of a day, or say why it was not read."""
        run, url = self.run, scoreboard_url(day)
        if url in self.gaps:
            return GAP
        fresh = stored_board(run.conn, url, run.now - BOARD_REUSE)
        if fresh is not None:
            self.stored_days.add(day)
            return fresh
        if not run.retry_failed and failed_since(
            run.conn, ESPN_EVENTS, url, run.now - RETRY_FAILED_AFTER
        ):
            return WAIT
        found: list[EspnEvent] = []
        notes: list[str] = []

        def unit(_stamp: object) -> int:
            found.extend(fetch_scoreboard_events(run.client, day, notes))
            return 1

        if not run.attempt(ESPN_EVENTS, url, unit, Reading(EVENTS_PARSER)):
            self.failures += 1
            return FAILED
        run.notes.extend(notes)
        return found

    def _summary(self, game_id: int, event_id: str) -> None:
        run, url = self.run, summary_url(event_id)
        if url in self.gaps:
            self.skipped[GAP] += 1
            return
        if not run.retry_failed and failed_since(
            run.conn, ESPN_SUMMARY, url, run.now - RETRY_FAILED_AFTER
        ):
            self.skipped[WAIT] += 1
            return
        unit, reading = event_unit(
            run,
            ESPN_SUMMARY,
            game_id,
            SUMMARY_PARSER,
            partial(_fetch, event_id, game_id),
            settled=self.settled,
        )
        before = run.unpublished
        ok = run.attempt(ESPN_SUMMARY, url, unit, reading)
        if ok:
            self.failures = 0
        elif run.unpublished == before:
            # The host answered for a summary that is not published yet, so that read is no failure.
            self.failures += 1

    def finish(self) -> None:
        """Name the games that this read left aside."""
        note_skips(self.run, ESPN_SUMMARY, self.skipped[GAP], self.skipped[WAIT])
        if self.skipped.get(FAILED):
            self.run.notes.append(
                f"{ESPN_SUMMARY}: {self.skipped[FAILED]} game(s) wait for the scoreboard of their "
                "day, which failed in this read"
            )
        if self.unmatched:
            names = describe([str(game_id) for game_id in self.unmatched])
            again = (
                "two such misses make a known gap"
                if self.settled
                else "the scoreboard is read again after a day"
            )
            self.run.notes.append(
                f"{ESPN_SUMMARY}: {len(self.unmatched)} game(s) have no ESPN event on the "
                f"scoreboard of their day ({names}), so their ESPN check stays skipped; {again}"
            )


def read_espn(run: RefreshRun, games: Sequence[GameRow], *, settled: bool = False) -> bool:
    """Read the ESPN summary of each game in ``games``. Each game is its own unit.

    The read stops after three failed units in a row, and when the time budget is spent. A day
    whose scoreboard is a known gap, or failed a day ago or less, is not asked for. A game that
    the scoreboard of its day does not list is named in one note, and it is no failure.
    ``settled`` is True for games that ended long ago, so an empty summary counts toward a gap.
    Return True when the read stopped before the last game.
    Design: docs/design/pbp-shift-dataset.md
    """
    state = espn_read(run, settled=settled)
    stopped = read_games(run, state, games)
    state.finish()
    return stopped


def espn_read(run: RefreshRun, *, settled: bool = False) -> EspnRead:
    """Return the state of one read of ESPN summaries. A caller that reads in parts keeps it.

    One state counts the failures of every part, so a refusing host stops the read after
    ``MAX_UNIT_FAILURES`` requests in total, and not once for each part.
    """
    return EspnRead(run, settled=settled)


def read_games(run: RefreshRun, state: EspnRead, games: Sequence[GameRow]) -> bool:
    """Read ``games`` through ``state``. Return True when the read stopped before the last game.

    The state keeps its failure count across calls, so a caller that reads one set of games per
    season shares one state and a stop of one season stops the later seasons too. The stop is
    checked before the set and before each game of it, so a set that starts with the count
    already spent reads nothing.
    """
    stopped = False
    for index, game in enumerate(games):
        if must_stop(run, ESPN_SUMMARY, state.failures, len(games) - index):
            stopped = True
            break
        state.read(game)
        progress_log.advance()
    return stopped


def espn_summaries(run: RefreshRun) -> None:
    """Read the ESPN summary of each final game of the last days that has none."""
    games = [
        game
        for game_id in games_missing_events(run, ESPN_SUMMARY)
        if (game := game_row(run.conn, game_id)) is not None
    ]
    with run.step(ESPN_SUMMARY, "missing", len(games)):
        read_espn(run, games)


def _summary_url_of(run: RefreshRun, game_id: int) -> str:
    """Return the URL that a read of the summary of ``game_id`` names now.

    A game with a known event reads the summary of that event. A game with no known event names
    the unmatched read, so the known-gap rule has one URL for each such game.
    """
    known = prior_event_id(run.conn, game_id)
    return unmatch_url(game_id) if known is None else summary_url(known)


def revisit_espn(run: RefreshRun) -> None:
    """Read again the summary of each final game whose read is due for a revisit (#35).

    A summary read on the game night reports a time-on-ice split that the host still changes,
    so a game that the store compares against such a summary is not settled. The due games share
    the bound and the notes of every revisit: the oldest first, a wait for a game over the bound,
    and no read of a known gap. Each read is settled, because the game ended long ago, so a
    scoreboard that never lists it makes a known gap.
    """
    due = reads_due(run.conn, run.now, REVISIT_AFTER_DAYS, ESPN_SUMMARY)
    games = {game_id: row for game_id in due if (row := game_row(run.conn, game_id)) is not None}
    if len(games) < len(due):
        run.notes.append(
            f"{ESPN_SUMMARY}: {len(due) - len(games)} due game(s) have no row in games, so their "
            "summary is not read again; read the game again"
        )

    def read_due(ids: list[int], _due: list[int]) -> object:
        """Read the summary of each due game that has a row."""
        return read_espn(run, [games[game_id] for game_id in ids], settled=True)

    revisit_reads(run, ESPN_SUMMARY, list(games), partial(_summary_url_of, run), read_due)
