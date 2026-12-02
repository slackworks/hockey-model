"""The unit that reads one game of an event source and reconciles the game (#35).

The play-by-play, the shift chart, and the ESPN summary share this unit. The derive hook writes
the rows of the observation, and then it reconciles the game in the same transaction. A failed
unit reconciles too, because a refused observation changes the status of the game.
Design: docs/design/pbp-shift-dataset.md
"""

import sqlite3
from collections.abc import Callable
from datetime import datetime

from hockey_model.sources.http import HttpClient
from hockey_model.sources.shape_errors import SourcePendingError
from hockey_model.store.db import StoreError
from hockey_model.store.recording import Reading
from hockey_model.store.refresh_context import MAX_UNIT_FAILURES, RefreshRun
from hockey_model.store.source_reads import ESPN_SUMMARY

Writer = Callable[[sqlite3.Connection, int], None]


def pending_note(
    run: RefreshRun, source: str, game_id: int, failure: Exception, *, settled: bool = False
) -> str | None:
    """Say that a resource is not published yet. Such a read never counts toward a known gap.

    ``settled`` is True for a resource that ended long ago: its absence becomes a known gap after
    two reads, so a feed that never publishes it does not hold the run for ever.
    """
    if not isinstance(failure, SourcePendingError):
        return None
    run.unpublished += 1
    again = "the next refresh reads it again"
    if settled:
        again = "two such reads make a known gap"
    return f"{source}: game {game_id}: {failure}; {again}"


def event_unit(
    run: RefreshRun,
    source: str,
    game_id: int,
    parser: str,
    fetch: Callable[[HttpClient], Writer],
    *,
    settled: bool = False,
) -> tuple[Callable[[datetime], int], Reading]:
    """Return the unit that reads one game of ``source``, and how its bytes are archived.

    ``fetch`` makes the one request and returns the writer of the parsed rows. A feed that is
    not published yet adds one to ``run.unpublished``, so the caller does not count the read as
    a failure. ``settled`` is True for a game that ended long ago: its empty feed is a failed read
    that counts toward a known gap, and it is no failure of the host.
    """
    held: list[Writer] = []

    def unit(_stamp: datetime) -> int:
        held.clear()
        held.append(fetch(run.client))
        return 1

    def derive(conn: sqlite3.Connection, obs_id: int) -> None:
        if len(held) != 1:
            raise StoreError(
                f"derive {source} {game_id}: the unit ended with no parsed rows; "
                "the derive hook runs only after a good unit"
            )
        held[0](conn, obs_id)
        run.reconcile_in_unit(game_id)

    def not_yet(failure: Exception) -> str | None:
        """Say that a feed is not published yet. Such a read never counts toward a known gap."""
        return pending_note(run, source, game_id, failure, settled=settled)

    # The URL of an ESPN summary names the ESPN event, so its key is the NHL game id.
    key = str(game_id) if source == ESPN_SUMMARY else None
    return unit, Reading(
        parser,
        key=key,
        expected_absence=not_yet,
        derive=derive,
        on_failure=lambda _conn: run.reconcile_in_unit(game_id),
        settled=settled,
    )


def must_stop(run: RefreshRun, source: str, failures: int, left: int) -> bool:
    """Return True, and note why, when a read of ``source`` must stop before the next game.

    The read stops after ``MAX_UNIT_FAILURES`` failed units in a row, when the time budget of a
    backfill is spent, and when the event budget of a plain refresh is spent (#392). ``left``
    is the count of games not tried.
    """
    if failures >= MAX_UNIT_FAILURES:
        run.stop(f"{source}: stopped after {failures} failed reads; {left} not tried")
        return True
    if run.out_of_time():
        run.stop(f"{source}: stopped, because the time ran out; {left} not tried")
        run.timed_out = True
        return True
    if run.out_of_events_time():
        run.stop(f"{source}: stopped, because the event backlog budget ran out; {left} not tried")
        run.events_timed_out = True
        return True
    return False
