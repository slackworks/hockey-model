"""The state that one refresh shares across its sources."""

import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from hockey_model import progress
from hockey_model.sources.errors import SourceError
from hockey_model.sources.http import HttpClient
from hockey_model.sources.shape_errors import SourceParseError, SourceShapeError
from hockey_model.store.archive import OK, STORE_ERROR, record_observation
from hockey_model.store.db import StoreError
from hockey_model.store.reconcile_game import forget_game, reconcile_game
from hockey_model.store.recording import (
    Capture,
    Reading,
    RecordedFetch,
    RecordingClient,
    key_of,
)
from hockey_model.store.source_reads import (
    EVENT_SOURCES,
    abandoned_urls,
    record_failed_read,
    record_read,
)
from hockey_model.types import HockeyModelError

# Errors that a bad source response or a bad stored schedule cause. Other errors are bugs.
SOURCE_FAILURES = (SourceError, SourceShapeError, SourceParseError, StoreError)
# A source that fails this many units in a row stops, so a dead host does not cost hours.
MAX_UNIT_FAILURES = 3


class DeriveError(HockeyModelError):
    """Raised when the rows that a good unit derives cannot be written.

    The bug is local, so it is not a source failure: the unit rolls back, no failed read is
    recorded, and the refresh stops with the cause named.
    """


def _derive(
    derive: Callable[[sqlite3.Connection, int], None],
    conn: sqlite3.Connection,
    observed: list[int],
    where: tuple[str, str],
) -> None:
    """Run the derive hook of a unit on the observation that holds its bytes.

    The hook takes one observation, so a unit with a hook makes exactly one request.
    """
    source, url = where
    if len(observed) != 1:
        raise DeriveError(
            f"derive {source} {url}: the unit made {len(observed)} recorded request(s), and a "
            "unit with a derive hook makes exactly one; split the unit by request"
        )
    try:
        derive(conn, observed[0])
    except StoreError as exc:
        raise DeriveError(f"derive {source} {url}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class RefreshReport:
    """What one refresh wrote, what failed, and what the reader of the data must credit."""

    written: dict[str, int]
    errors: tuple[HockeyModelError, ...]
    notes: tuple[str, ...]
    credits: tuple[str, ...]
    # True when a backfill read every window, False when it stopped early, None without one.
    backfill_complete: bool | None = None
    # True when the time budget stopped a step. It says why the backfill is not complete, so a
    # caller does not blame the budget for a source failure that stopped the run first.
    timed_out: bool = False
    # True when the event backlog budget of a plain refresh stopped a read of an event source.
    # It is separate from ``timed_out``, because that field says why a backfill is not complete.
    events_timed_out: bool = False
    # For each event source, the count of final games from ``EVENT_FIRST_DAY`` on, older than the
    # window of a plain refresh, that have no good read after this run (#369, #392). An empty dict
    # means that the count was not made. A game from before ``EVENT_FIRST_DAY`` is not counted,
    # because the backfill never reads it, so the count reaches zero.
    events_unread: Mapping[str, int] = field(default_factory=dict)
    # The season of the newest game that the event backlog read of a plain refresh tried, as
    # ``YYYYYYYY``. None means that the read did not run, so the report names no year.
    events_year: int | None = None
    # The count of reads that found a resource not published yet. A count that stays high over
    # many runs names a feed that stopped publishing, not a run that waited.
    pending: int = 0


@dataclass
class RefreshRun:
    """One refresh in progress. A source runs its work in units through ``attempt``."""

    conn: sqlite3.Connection
    client: HttpClient
    now: datetime
    backfill_from: date | None = None
    clock: Callable[[], datetime] | None = None
    deadline: datetime | None = None
    # The seconds that a plain refresh may spend on the event backlog. It is separate from
    # ``deadline``, which stops a backfill, so a report day keeps the model inputs and spends a
    # small budget of its own on the backlog (#392).
    events_budget: timedelta | None = None
    # The end of the time that the event backlog may use. It starts when the backlog step starts,
    # so the model inputs that run before it do not spend it.
    events_deadline: datetime | None = None
    backfill_complete: bool | None = None
    written: Counter[str] = field(default_factory=Counter)
    errors: list[HockeyModelError] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Read the MoneyPuck files even when they are fresh, instead of after the weekly refresh.
    reread_moneypuck: bool = False
    # Read a unit again that earlier reads left as a known gap. One good read clears the gap.
    retry_skipped: bool = False
    # Read a unit again that failed less than ``RETRY_FAILED_AFTER`` ago. A parser fix makes
    # the wait pointless, and the archived bytes then still hold the response (#35).
    retry_failed: bool = False
    credits: list[str] = field(default_factory=list)
    # True once a step stopped because the time budget ran out. It is the only reason that
    # makes a stopped backfill a budget stall, so a source failure is never blamed on the budget.
    timed_out: bool = False
    # True once a read of an event source stopped because the event budget of a plain refresh ran
    # out. See ``RefreshReport.events_timed_out``.
    events_timed_out: bool = False
    # The count of reads that found a resource not published yet, such as an event feed or a
    # boxscore. A read of that kind is no failure, so a loop that counts failures compares this
    # count before and after a unit. See ``RefreshReport.pending``.
    unpublished: int = 0
    # The boxscores this refresh already read, so one game costs one request per refresh.
    boxscores_read: set[int] = field(default_factory=set)
    # The time of the newest read of the clock, for the progress lines.
    last_stamp: datetime | None = None
    # See ``RefreshReport.events_unread``.
    events_unread: dict[str, int] = field(default_factory=dict)
    # See ``RefreshReport.events_year``.
    events_year: int | None = None

    def stamp(self) -> datetime:
        """Return the time to store with a read: the clock when one is set, else ``now``."""
        self.last_stamp = self.now if self.clock is None else self.clock()
        return self.last_stamp

    def reconcile_in_unit(self, game_id: int) -> None:
        """Reconcile one game inside the transaction of the running unit (#35).

        The reconcile code runs under a savepoint, because the unit may be a boxscore read that
        the model uses, and a fault of the event dataset must not undo it. A store error leaves
        the game with no status, as ``reconcile_game`` makes it. A fault of the project rolls back
        the writes of the reconcile code and removes the status of the game, and the notes name
        both faults, so the next refresh reconciles the game again. A fault that is not a project
        error is a bug: it rolls back in the same way and then stops the refresh, because a note
        would hide it.
        """
        self.conn.execute("SAVEPOINT reconcile_game")
        fault: HockeyModelError | None = None
        try:
            reconcile_game(self.conn, game_id, self.last_stamp or self.now)
        except StoreError as exc:
            self.notes.append(f"reconcile: {exc}")
        except HockeyModelError as exc:
            fault = exc
        except Exception:
            self.conn.execute("ROLLBACK TO reconcile_game")
            forget_game(self.conn, game_id)
            self.conn.execute("RELEASE reconcile_game")
            raise
        if fault is not None:
            self.conn.execute("ROLLBACK TO reconcile_game")
            forget_game(self.conn, game_id)
            self.notes.append(f"reconcile: game {game_id}: {type(fault).__name__}: {fault}")
        self.conn.execute("RELEASE reconcile_game")

    def stop(self, note: str) -> None:
        """Record why a read stopped, in the notes of the refresh and in the progress step."""
        self.notes.append(note)
        progress.stopped(note)

    def step(self, kind: str, label: str, total: int) -> AbstractContextManager[progress.Step]:
        """Return the progress step of one read: ``kind`` names the work, ``label`` its range."""
        return progress.step("refresh", f"{kind}[{label}]", total=total, budget=self.seconds_left())

    def seconds_left(self) -> float | None:
        """Return the seconds of the time budget that are left, or None when there is none.

        The event budget of a plain refresh is the budget of its event steps, so the progress
        line of a backlog read shows the time that it has left (#392).
        """
        end = self.deadline if self.deadline is not None else self.events_deadline
        if end is None:
            return None
        # The last stamp is the time of the latest read. The clock is not read again here, so a
        # progress line does not change the times that a refresh stores.
        return max(0.0, (end - (self.last_stamp or self.now)).total_seconds())

    def out_of_time(self) -> bool:
        """Return True once the time budget of this refresh is spent."""
        return self.deadline is not None and self.stamp() >= self.deadline

    def start_events_budget(self) -> None:
        """Start the budget of the event backlog, so the steps before it do not spend it."""
        # The clock is read once, because a refresh with no clock stores ``now`` on every read.
        started = self.stamp()
        if self.events_budget is not None:
            self.events_deadline = started + self.events_budget

    def out_of_events_time(self) -> bool:
        """Return True once a plain refresh has spent its budget for the event backlog."""
        return self.events_deadline is not None and self.stamp() >= self.events_deadline

    def skipped(self, source: str) -> frozenset[str]:
        """Return the URLs of ``source`` that this refresh skips as known gaps."""
        return frozenset() if self.retry_skipped else abandoned_urls(self.conn, source)

    def attempt(
        self,
        source: str,
        url: str,
        unit: Callable[[datetime], int],
        reading: Reading,
    ) -> bool:
        """Run one unit of work in one transaction. Return False when it wrote nothing.

        A failed unit writes nothing, adds its error to the report, and leaves a
        ``source_reads`` row with ``ok = 0``. The unit returns the rows it wrote.

        Each request that the unit makes writes one ``observations`` row with its bytes, in
        the same transaction as the rows that the unit wrote. ``reading`` names the parser, and
        says whether the bytes are kept.

        ``reading.expected_absence`` takes the failure and returns a note when the failure is a
        resource that does not exist yet. The note replaces the error, and no failed read is
        stored, so the absence never becomes a known gap, unless ``reading.settled`` is set.
        The request still writes its observation, with the status of the failure. The next
        refresh tries the unit again.
        The return value is False for an expected absence too, so a caller that counts failures
        counts it, and the callback must name one file only.
        """
        # RecordingClient refuses a source that a refresh does not record, before any request.
        stamp = self.stamp()
        capture = Capture(source, reading.key or key_of(source, url), stamp, reading)
        inner = self.client
        recorded = RecordingClient(inner, source)
        self.client = recorded
        try:
            with self.conn:
                written = unit(stamp)
                record_read(self.conn, source, url, stamp)
                observed = self._observe(capture, recorded.records, None)
                if reading.derive is not None:
                    _derive(reading.derive, self.conn, observed, (source, url))
        except DeriveError as exc:
            # The unit rolled back, so the rows are gone. The bytes that reached the hook stay in
            # the archive, because the next read can bring different bytes. The error is local,
            # so no failed read is recorded, and the refresh stops until the code is fixed.
            with self.conn:
                for fetch in capture.fetches(recorded.records, exc):
                    # The status is not ok, so a revisit that failed here is still due.
                    failed = replace(fetch, status=STORE_ERROR, error=str(exc))
                    record_observation(self.conn, failed if fetch.status == OK else fetch)
            raise
        except SOURCE_FAILURES as exc:
            absent = reading.expected_absence(exc) if reading.expected_absence else None
            if absent is not None:
                # The request ran, so the archive keeps the row that says what it returned. Only
                # the failed read and the error are absent, so the absence never becomes a gap.
                with self.conn:
                    self._observe(capture, recorded.records, exc)
                    if reading.settled:
                        record_failed_read(self.conn, source, url, stamp, exc)
                    self._after_failure(reading)
                self.notes.append(absent)
                return False
            with self.conn:
                record_failed_read(self.conn, source, url, stamp, exc)
                self._observe(capture, recorded.records, exc)
                self._after_failure(reading)
            self._report_failure(source, exc)
            return False
        finally:
            self.client = inner
        self.written[source] += written
        return True

    def _after_failure(self, reading: Reading) -> None:
        """Run the failure hook of a reading, in the transaction that records the failure."""
        if reading.on_failure is not None:
            reading.on_failure(self.conn)

    def _report_failure(self, source: str, failure: HockeyModelError) -> None:
        """Report a failed unit. The failure of an event source is a note, not an error.

        The model reads no event, so an outage of the play-by-play or shift chart host must not
        fail the refresh and stop the daily prepare before its backtest.
        """
        if source in EVENT_SOURCES:
            self.notes.append(f"{source}: {failure}")
        else:
            self.errors.append(failure)

    def _observe(
        self, capture: Capture, records: list[RecordedFetch], failure: Exception | None
    ) -> list[int]:
        """Write one observation for each request that the unit made, and return their ids.

        A failed unit writes them after its rollback, with the failure status and the bytes
        that did arrive, so a shape failure keeps the payload that caused it (#82).
        """
        return [record_observation(self.conn, fetch) for fetch in capture.fetches(records, failure)]

    def report(self) -> RefreshReport:
        """Return the final report of this run."""
        return RefreshReport(
            dict(self.written),
            tuple(self.errors),
            tuple(self.notes),
            tuple(self.credits),
            self.backfill_complete,
            self.timed_out,
            self.events_timed_out,
            dict(self.events_unread),
            self.events_year,
            self.unpublished,
        )
