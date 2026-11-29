"""Capture the bytes of each request, and name the key of the resource that a URL reads."""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from hockey_model.sources.errors import SourceError
from hockey_model.sources.http import HttpClient
from hockey_model.sources.sanitize import strip_market_fields
from hockey_model.sources.shape_errors import SourceParseError, SourceShapeError
from hockey_model.store.archive import (
    HTTP_ERROR,
    OK,
    SHAPE_ERROR,
    STORE_ERROR,
    Fetch,
    canonical_bytes,
    is_market_source,
)
from hockey_model.store.db import StoreError
from hockey_model.store.source_reads import BOXSCORES, NHL_PBP, NHL_SHIFTS, SCORES

if TYPE_CHECKING:
    from collections.abc import Callable

_SCORE_DAY = re.compile(r"/([0-9]{4}-[0-9]{2}-[0-9]{2})\Z")
# A game id is always ten digits, and the bounds say so, so a short id never becomes a key.
_GAME_ID = re.compile(r"[0-9]{10}")
_BOXSCORE = re.compile(r"/gamecenter/([0-9]{10})/boxscore\Z")
_PLAY_BY_PLAY = re.compile(r"/gamecenter/([0-9]{10})/play-by-play\Z")
_SHIFT_CHART = re.compile(r"\?cayenneExp=gameId=([0-9]{10})\Z")


@dataclass(frozen=True, slots=True)
class RecordedFetch:
    """One request that a unit of work made, with its outcome."""

    url: str
    status: str
    body: bytes | None
    error: str | None


class RecordingClient(HttpClient):
    """Serve every request through an inner client, and keep each request's outcome.

    ``records`` holds one entry for each request that the unit made, in call order, so a
    request that failed still reaches the archive with the stage that failed.

    A payload of a market source loses its market fields before it reaches the unit and the
    archive, so no price data reaches the store (#82). The source name decides that, so a
    caller cannot forget it.
    """

    def __init__(self, inner: HttpClient, source: str) -> None:
        super().__init__()
        self._inner = inner
        self._sanitize = is_market_source(source)
        self.records: list[RecordedFetch] = []

    def get(self, source: str, url: str) -> bytes:
        """Fetch ``url`` through the inner client, and keep the outcome.

        Every failure reaches the archive, including one that the client does not name as a
        source failure, so the record of a request is never missing.
        """
        try:
            body = self._inner.get(source, url)
        except SourceError as exc:
            self.records.append(RecordedFetch(url, HTTP_ERROR, None, str(exc)))
            raise
        except Exception as exc:
            # No body arrived, so the record takes the status of a failed fetch, and its error
            # text keeps the class name of the failure that the client did not name.
            self.records.append(
                RecordedFetch(url, HTTP_ERROR, None, f"{type(exc).__name__}: {exc}")
            )
            raise SourceError(source, url, f"fetch failed unexpectedly: {exc}") from exc
        cleaned = self._cleaned(body)
        if cleaned is None:
            # The parser gets the raw bytes and names the fault. The archive keeps none of them,
            # because the bytes of a market source may hold the market fields (#35).
            note = "body is not JSON that can be cleaned; not archived because it may hold prices"
            self.records.append(RecordedFetch(url, OK, None, note))
            return body
        self.records.append(RecordedFetch(url, OK, cleaned, None))
        return cleaned

    def _cleaned(self, body: bytes) -> bytes | None:
        """Return ``body`` without its market fields, or None when it cannot be cleaned.

        A body that is not JSON, or that nests deeper than the cleaner can read, cannot be
        checked for market fields. A source with no market fields returns its body unchanged.
        """
        if not self._sanitize:
            return body
        try:
            return canonical_bytes(strip_market_fields(json.loads(body)))
        except ValueError, RecursionError:
            return None


@dataclass(frozen=True, slots=True)
class Reading:
    """How one unit of work is read and archived.

    ``parser`` names the code that reads the payload, as ``<name>:<version>``. A parser change
    that can change a parsed row gets a new version. ``keep_body`` is False for a file that the
    store keeps at the row level only, so its observation says that the fetch ran and no bytes
    of it are kept. ``expected_absence`` turns a failure into a note when the resource does not
    exist yet. ``key`` names the resource when the URL does not, such as the NHL game id of an
    ESPN summary. ``derive`` runs after a good unit, in the same transaction, with the id of the
    observation that holds the bytes of the unit. A source with versioned rows writes them there.
    ``on_failure`` runs after a failed unit, in the transaction that writes its observation, so a
    status that reads the newest observation sees the failure with it. ``settled`` says that the
    resource has been final for a long time, so an expected absence is a failed read: the
    abandon rule can then make it a known gap, and the next run does not ask for it again.
    """

    parser: str
    expected_absence: Callable[[Exception], str | None] | None = None
    keep_body: bool = True
    key: str | None = None
    derive: Callable[[sqlite3.Connection, int], None] | None = None
    on_failure: Callable[[sqlite3.Connection], None] | None = None
    settled: bool = False

    def __post_init__(self) -> None:
        """Refuse a key that is not an NHL game id, so a short id never becomes a key."""
        if self.key is not None and _GAME_ID.fullmatch(self.key) is None:
            raise StoreError(
                f"read {self.parser}: key {self.key!r} is not an NHL game id; the key of a "
                "reading names a game, as ten ASCII digits"
            )


@dataclass(frozen=True, slots=True)
class Capture:
    """The facts that every request of one unit shares: its source, key, time, and reading."""

    source: str
    key: str | None
    stamp: datetime
    reading: Reading

    def fetches(self, records: list[RecordedFetch], failure: Exception | None) -> list[Fetch]:
        """Return one ``Fetch`` for each request that the unit made.

        A request that failed keeps its own status and error, so a good response beside a
        failed one stays ``ok``. ``failure`` names a unit that raised after its requests, and
        ``_outcome`` says which record it belongs to.
        """
        last = len(records) - 1
        return [self._fetch(index, record, failure, last) for index, record in enumerate(records)]

    def _fetch(
        self, index: int, record: RecordedFetch, failure: Exception | None, last: int
    ) -> Fetch:
        """Return the ``Fetch`` to store for ``record``, with the failure that belongs to it."""
        status, error = self._outcome(record, failure, index == last)
        return Fetch(
            self.source,
            record.url,
            self.stamp,
            status,
            self.reading.parser,
            key=self.key,
            body=record.body if self.reading.keep_body else None,
            error=error,
        )

    def _outcome(
        self, record: RecordedFetch, failure: Exception | None, is_last: bool
    ) -> tuple[str, str | None]:
        """Return the status and error to store for ``record``.

        A parser reads the body that it fetched, so a parse failure rejected the last body that
        the unit took, and only that body takes the failure. A source failure came from one
        request, and ``SourceError`` names it. A store failure rejected the rows, not the
        bytes, so it leaves the status of every body alone. A request that already failed keeps
        its own outcome.
        """
        if record.status != OK or failure is None:
            return record.status, record.error
        status = status_of(failure)
        if status == SHAPE_ERROR and is_last:
            return status, str(failure)
        if isinstance(failure, SourceError) and failure.url == record.url:
            return status, str(failure)
        return record.status, record.error


def status_of(failure: Exception) -> str:
    """Return the archive status that names the stage of ``failure``."""
    if isinstance(failure, SourceShapeError | SourceParseError):
        return SHAPE_ERROR
    return HTTP_ERROR if isinstance(failure, SourceError) else STORE_ERROR


def key_of(source: str, url: str) -> str | None:
    """Return the key of the resource that ``url`` reads, or ``None`` when it has none.

    A boxscore is keyed on its game and a score day on its date. A live feed is one URL with
    one current value, so its observations carry no key.
    """
    if source == SCORES:
        found = _SCORE_DAY.search(url)
        # A date that the pattern accepts can still name no day, such as 2026-13-45.
        return None if found is None or not _is_date(found[1]) else found[1]
    pattern = {BOXSCORES: _BOXSCORE, NHL_PBP: _PLAY_BY_PLAY, NHL_SHIFTS: _SHIFT_CHART}.get(source)
    found = None if pattern is None else pattern.search(url)
    return None if found is None else found[1]


def _is_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True
