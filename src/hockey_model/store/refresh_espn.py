"""The ESPN summary step of a refresh: skater time on ice of final games (#35, #367).

A game needs the ESPN event id, and the scoreboard of its day lists it. One read of that
scoreboard serves every game of the day. Each summary is one unit that writes its rows and then
reconciles the game, and a refused summary reconciles it too, so check 6 sees the refusal.
Design: docs/design/pbp-shift-dataset.md
"""

from collections.abc import Sequence
from datetime import date
from functools import partial

from hockey_model import progress as progress_log
from hockey_model.game_day import game_day_of
from hockey_model.sources.espn_events import (
    EVENTS_PARSER,
    EspnEvent,
    fetch_scoreboard_events,
    scoreboard_url,
)
from hockey_model.sources.espn_summary import SUMMARY_PARSER, fetch_summary, summary_url
from hockey_model.sources.http import HttpClient
from hockey_model.sources.nhl import GameRow
from hockey_model.store.db import StoreError
from hockey_model.store.espn_match import match_event
from hockey_model.store.event_unit import Writer, event_unit, must_stop
from hockey_model.store.event_writes import write_espn
from hockey_model.store.reads import game_row
from hockey_model.store.recording import Reading
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_events import games_missing_events
from hockey_model.store.refresh_nhl import RETRY_FAILED_AFTER
from hockey_model.store.source_reads import ESPN_EVENTS, ESPN_SUMMARY, failed_since

MAX_NAMED = 5


def _fetch(event_id: str, game_id: int, client: HttpClient) -> Writer:
    rows = fetch_summary(client, event_id)
    return lambda conn, obs_id: write_espn(conn, obs_id, game_id, rows)


def _scoreboard(run: RefreshRun, day: date, gaps: frozenset[str]) -> list[EspnEvent] | None:
    """Read the scoreboard of a day, or return None when it is a known gap or the read failed."""
    url = scoreboard_url(day)
    if url in gaps:
        return None
    found: list[EspnEvent] = []

    def unit(_stamp: object) -> int:
        found.extend(fetch_scoreboard_events(run.client, day))
        return 1

    return found if run.attempt(ESPN_EVENTS, url, unit, Reading(EVENTS_PARSER)) else None


class _EspnRead:
    """The state of one read of ESPN summaries: the scoreboards read so far and the failures."""

    def __init__(self, run: RefreshRun) -> None:
        self.run = run
        self.gaps = run.skipped(ESPN_SUMMARY) | run.skipped(ESPN_EVENTS)
        self.boards: dict[date, list[EspnEvent] | None] = {}
        self.unmatched: list[int] = []
        self.failures = 0

    def read(self, game: GameRow) -> None:
        """Read the summary of one game, after the scoreboard of its day."""
        day = game_day_of(game.start)
        if day not in self.boards:
            self.boards[day] = _scoreboard(self.run, day, self.gaps)
            self.failures = self.failures + 1 if self.boards[day] is None else 0
        board = self.boards[day]
        if board is None:
            return
        try:
            event = match_event(game, board)
        except StoreError as exc:
            self.run.notes.append(f"{ESPN_SUMMARY}: {exc}")
            return
        if event is None:
            self.unmatched.append(game.game_id)
        else:
            self._summary(game.game_id, event.event_id)

    def _summary(self, game_id: int, event_id: str) -> None:
        run = self.run
        url = summary_url(event_id)
        if url in self.gaps or failed_since(
            run.conn, ESPN_SUMMARY, url, run.now - RETRY_FAILED_AFTER
        ):
            return
        unit, reading = event_unit(
            run, ESPN_SUMMARY, game_id, SUMMARY_PARSER, partial(_fetch, event_id, game_id)
        )
        before = run.unpublished
        ok = run.attempt(ESPN_SUMMARY, url, unit, reading)
        # The host answered for a summary that is not published yet, so the read is no failure.
        self.failures = (
            self.failures if run.unpublished > before else (0 if ok else self.failures + 1)
        )

    def note_unmatched(self) -> None:
        """Name the games that the scoreboard of their day does not list."""
        if not self.unmatched:
            return
        shown = ", ".join(str(game_id) for game_id in self.unmatched[:MAX_NAMED])
        more = len(self.unmatched) - MAX_NAMED
        names = shown if more <= 0 else f"{shown} and {more} more"
        self.run.notes.append(
            f"{ESPN_SUMMARY}: {len(self.unmatched)} game(s) have no ESPN event on the scoreboard "
            f"of their day ({names}); the next refresh looks again"
        )


def read_espn(run: RefreshRun, games: Sequence[GameRow]) -> None:
    """Read the ESPN summary of each game in ``games``. Each game is its own unit.

    The read stops after three failed units in a row, and when the time budget is spent. A game
    that the scoreboard of its day does not list is named in one note, and it is no failure.
    """
    state = _EspnRead(run)
    for index, game in enumerate(games):
        if must_stop(run, ESPN_SUMMARY, state.failures, len(games) - index):
            break
        state.read(game)
        progress_log.advance()
    state.note_unmatched()


def espn_summaries(run: RefreshRun) -> None:
    """Read the ESPN summary of each final game of the last days that has none."""
    games = [
        game
        for game_id in games_missing_events(run, ESPN_SUMMARY)
        if (game := game_row(run.conn, game_id)) is not None
    ]
    with run.step(ESPN_SUMMARY, "missing", len(games)):
        read_espn(run, games)
