"""Import the plays that a sportsbettr store kept, as observations of this store (#35).

sportsbettr keeps each play of the play-by-play feed and one fetch time for each game. An import
writes one observation of ``nhl_pbp`` for each game, with the source fetch time in ``fetched_at``
and the time of the import in ``observation_imports``, so the two times never mix. The parsed
rows hold no owner team and no roster, because sportsbettr kept neither. A game with no fetch
time is skipped and named, and the import never invents a time. The import reads the source
store read-only and never changes it. A second import of the same store adds nothing.
Design: docs/design/pbp-shift-dataset.md
"""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from hockey_model.sources.nhl_events import pbp_url
from hockey_model.sources.shape_errors import SourceParseError, SourceShapeError
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER, parse_plays
from hockey_model.store.archive import OK, SHAPE_ERROR, Fetch, canonical_bytes, record_observation
from hockey_model.store.db import StoreError
from hockey_model.store.event_writes import write_pbp
from hockey_model.store.refresh_nhl import describe
from hockey_model.store.source_reads import NHL_PBP
from hockey_model.store.timestamps import iso_utc

ORIGIN = "sportsbettr:nhl_plays"
TABLES = ("nhl_plays", "nhl_play_fetches")
# An NHL game id is ten ASCII digits. \d would also accept other scripts.
_GAME_ID = re.compile(r"[0-9]{10}")
# The latest second that the import takes as a fetch time, the start of 2100. A larger value is a
# fault of the source, not a fetch.
_LAST_SECOND = 4_102_444_800


@dataclass(frozen=True, slots=True)
class SourceGame:
    """One game of the source store, as the source wrote it.

    ``fetched_at`` is None when the source holds no valid fetch time. ``source_time`` is the time
    as the source wrote it. ``play_count`` is the count that the source recorded at the fetch.
    """

    game_id: str
    fetched_at: datetime | None
    source_time: str | None
    play_count: int | None
    plays: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class ImportReport:
    """What an import did. A skipped game stays in the source store, and its reason is named."""

    path: str
    games: int
    imported: int
    already_imported: int
    refused: int
    skipped: int
    notes: tuple[str, ...]


def _fetch_time(value: object) -> datetime | None:
    """Return the UTC time of a source second count, or None when it is not a valid time."""
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < _LAST_SECOND:
        return None
    return datetime.fromtimestamp(value, UTC)


def _require_tables(source: sqlite3.Connection, path: Path) -> None:
    rows = source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    found = {name for (name,) in rows}
    missing = [table for table in TABLES if table not in found]
    if missing:
        raise StoreError(
            f"import sportsbettr plays from {str(path)!r}: the store has no table "
            f"{', '.join(missing)}; pass the data/cache.db of sportsbettr"
        )


def _plays(source: sqlite3.Connection, game_id: object) -> tuple[object, ...]:
    rows = source.execute(
        "SELECT raw_json FROM nhl_plays WHERE game_id = ? ORDER BY sort_order, event_id",
        (game_id,),
    )
    return tuple(json.loads(raw) for (raw,) in rows)


def read_source(path: Path) -> Iterator[SourceGame]:
    """Yield each game of the sportsbettr store at ``path``, opened read-only.

    A game with a fetch marker comes first, in game id order. A game with plays and no marker
    comes after them, with no fetch time.
    """
    if not path.is_file():
        raise StoreError(
            f"import sportsbettr plays: there is no file at {str(path)!r}; pass the "
            "data/cache.db of sportsbettr"
        )
    source = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)
    try:
        _require_tables(source, path)
        markers = source.execute(
            "SELECT game_id, fetched_ts, play_count FROM nhl_play_fetches ORDER BY game_id"
        ).fetchall()
        for game_id, stamp, count in markers:
            yield SourceGame(
                str(game_id), _fetch_time(stamp), str(stamp), count, _plays(source, game_id)
            )
        orphans = source.execute(
            "SELECT DISTINCT game_id FROM nhl_plays"
            " WHERE game_id NOT IN (SELECT game_id FROM nhl_play_fetches) ORDER BY game_id"
        ).fetchall()
        for (game_id,) in orphans:
            yield SourceGame(str(game_id), None, None, None, _plays(source, game_id))
    finally:
        source.close()


def _checked_time(game: SourceGame) -> datetime:
    """Return the fetch time of ``game``, or raise naming the game when it has no timezone."""
    moment = game.fetched_at
    if moment is None or moment.tzinfo is None:
        raise StoreError(
            f"import game {game.game_id}: source time {game.source_time!r} has no timezone; "
            "pass a UTC datetime"
        )
    return moment


def _skip_reason(game: SourceGame) -> str | None:
    """Return why the import leaves ``game`` in the source store, or None when it is imported."""
    if _GAME_ID.fullmatch(game.game_id) is None:
        return "the game id is not ten digits"
    if game.fetched_at is None:
        return "the source holds no valid fetch time"
    if not game.plays:
        return "the source holds no play"
    if game.play_count != len(game.plays):
        return f"the source recorded {game.play_count} plays and holds {len(game.plays)}"
    return None


def _already(conn: sqlite3.Connection, fetch: Fetch, sha256: str) -> bool:
    found = conn.execute(
        "SELECT 1 FROM observations WHERE source = ? AND key = ? AND fetched_at = ? AND sha256 = ?",
        (fetch.source, fetch.key, iso_utc(fetch.fetched_at), sha256),
    ).fetchone()
    return found is not None


def _import_game(
    conn: sqlite3.Connection, game: SourceGame, fetched_at: datetime, imported_at: datetime
) -> str:
    """Write one game. Return ``imported``, ``already``, or ``refused``."""
    body = canonical_bytes({"plays": list(game.plays)})
    status, error, rows = OK, None, None
    try:
        rows = parse_plays(json.loads(body), int(game.game_id))
    except (SourceParseError, SourceShapeError) as exc:
        status, error = SHAPE_ERROR, str(exc)
    url = pbp_url(int(game.game_id))
    fetch = Fetch(NHL_PBP, url, fetched_at, status, IMPORT_PARSER, game.game_id, body, error)
    if _already(conn, fetch, hashlib.sha256(body).hexdigest()):
        return "already"
    with conn:
        obs_id = record_observation(conn, fetch)
        conn.execute(
            "INSERT INTO observation_imports (obs_id, imported_at, origin, source_time)"
            " VALUES (?,?,?,?)",
            (obs_id, iso_utc(imported_at), ORIGIN, game.source_time),
        )
        if rows is not None:
            write_pbp(conn, obs_id, rows)
    return "imported" if rows is not None else "refused"


def import_games(
    conn: sqlite3.Connection, games: Iterable[SourceGame], imported_at: datetime, path: str = ""
) -> ImportReport:
    """Import ``games`` into the store. Each game is one transaction, so a rerun resumes."""
    counts = {"imported": 0, "already": 0, "refused": 0}
    skipped: list[str] = []
    total = 0
    for game in games:
        total += 1
        reason = _skip_reason(game)
        if reason is not None:
            skipped.append(f"{game.game_id}: {reason}")
            continue
        counts[_import_game(conn, game, _checked_time(game), imported_at)] += 1
    notes = (
        (f"skipped {len(skipped)} game(s) that stay in the source store: {describe(skipped)}",)
        if skipped
        else ()
    )
    return ImportReport(
        path, total, counts["imported"], counts["already"], counts["refused"], len(skipped), notes
    )
