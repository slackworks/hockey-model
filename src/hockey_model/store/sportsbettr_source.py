"""Read the plays that a sportsbettr store kept (#35). This module never writes the source.

The source file is untrusted input. It opens read-only and immutable, with the SQLite settings
that limit what a crafted schema or row can do, and a fault in one game becomes a reason for that
game and does not stop the games after it. A source with a write-ahead log or a rollback journal
is refused, because a program may still write it and an immutable open would then read a torn
state. The safest input is a copy that SQLite made with `.backup`: the copy is one file with no
journal beside it.
Design: docs/design/pbp-shift-dataset.md
"""

import json
import re
import sqlite3
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from hockey_model.sources.policy import HOST_POLICIES
from hockey_model.store.db import StoreError, read_only_uri

# The columns that the import reads, for each table of the source.
TABLES: Mapping[str, tuple[str, ...]] = {
    "nhl_plays": ("game_id", "event_id", "sort_order", "raw_json"),
    "nhl_play_fetches": ("game_id", "fetched_ts", "play_count"),
}
# A native read stops at this size, so an import of one game stops there too.
MAX_BODY_BYTES = HOST_POLICIES["api-web.nhle.com"].max_body_bytes
# The latest second that the import takes as a fetch time, the start of 2100. A larger value is a
# fault of the source, not a fetch.
LAST_SECOND = 4_102_444_800
# A virtual table or a generated column runs code of the foreign schema when SQLite reads it.
_UNSAFE_SQL = re.compile(r"\b(VIRTUAL|GENERATED)\b", re.IGNORECASE)
_PRAGMAS = ("trusted_schema = OFF", "cell_size_check = ON", "mmap_size = 0")
# An immutable open takes no lock and skips the hot-journal check, so a journal file of either
# kind means that the source may be in the middle of a write.
_LOGS = (("-wal", "write-ahead log"), ("-journal", "rollback journal"))


@dataclass(frozen=True, slots=True)
class SourceGame:
    """One game of the source store, as the source wrote it.

    ``fetched_at`` is None when the source holds no valid fetch time. ``source_time`` is the time
    as the source wrote it, and None when the source has no fetch marker. ``play_count`` is the
    count that the source recorded at the fetch. ``fault`` says why the plays cannot be read.
    """

    game_id: str
    fetched_at: datetime | None
    source_time: str | None
    play_count: int | None
    plays: tuple[object, ...]
    fault: str | None = None


def fetch_time(value: object) -> datetime | None:
    """Return the UTC time of a source second count, or None when it is not a valid time."""
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < LAST_SECOND:
        return None
    return datetime.fromtimestamp(value, UTC)


def _open(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise StoreError(
            f"import sportsbettr plays: there is no file at {str(path)!r}; pass the "
            "data/cache.db of sportsbettr"
        )
    for suffix, label in _LOGS:
        log = Path(f"{path}{suffix}")
        if log.is_file() and log.stat().st_size > 0:
            raise StoreError(
                f"import sportsbettr plays from {str(path)!r}: the store has a {label} at "
                f"{str(log)!r}, so a program may still write it or a crash left it; stop the "
                "refresh of sportsbettr, or make a copy with `sqlite3 data/cache.db "
                '".backup /path/copy.db"` and pass the copy'
            )
    try:
        source = sqlite3.connect(read_only_uri(path.resolve()) + "&immutable=1", uri=True)
        source.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        source.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BODY_BYTES)
        for pragma in _PRAGMAS:
            source.execute(f"PRAGMA {pragma}")
    except sqlite3.Error as exc:
        raise StoreError(
            f"import sportsbettr plays from {str(path)!r}: cannot open the file read-only ({exc}); "
            "pass the data/cache.db of sportsbettr"
        ) from exc
    return source


def _check_schema(source: sqlite3.Connection, path: Path) -> None:
    where = f"import sportsbettr plays from {str(path)!r}"
    try:
        found = dict(source.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    except sqlite3.DatabaseError as exc:
        raise StoreError(
            f"{where}: the file is not a readable SQLite database ({exc}); pass the "
            "data/cache.db of sportsbettr"
        ) from exc
    missing = [table for table in TABLES if table not in found]
    if missing:
        raise StoreError(
            f"{where}: the store has no table {', '.join(missing)}; pass the data/cache.db of "
            "sportsbettr"
        )
    for table, columns in TABLES.items():
        if _UNSAFE_SQL.search(found[table] or ""):
            raise StoreError(
                f"{where}: table {table} is virtual or has generated columns; the import reads "
                "plain tables only"
            )
        have = {row[1] for row in source.execute(f"PRAGMA table_info({table})")}
        absent = [column for column in columns if column not in have]
        if absent:
            raise StoreError(f"{where}: table {table} has no column {', '.join(absent)}")


def _plays(source: sqlite3.Connection, game_id: object) -> tuple[tuple[object, ...], str | None]:
    """Return the plays of one game, or the reason that they cannot be read."""
    try:
        rows = source.execute(
            "SELECT raw_json FROM nhl_plays WHERE game_id = ? ORDER BY sort_order, event_id",
            (game_id,),
        ).fetchall()
    except sqlite3.Error as exc:
        return (), f"the plays cannot be read ({exc})"
    plays: list[object] = []
    for (raw,) in rows:
        if not isinstance(raw, str | bytes):
            return (), f"a play row holds {type(raw).__name__}, not JSON text"
        try:
            plays.append(json.loads(raw))
        except ValueError, RecursionError:
            return (), "a play is not valid JSON that the import can read"
    return tuple(plays), None


def read_source(path: Path) -> Generator[SourceGame]:
    """Yield each game of the sportsbettr store at ``path``, opened read-only.

    A game with a fetch marker comes first, in game id order. A game with plays and no marker
    comes after them, with no fetch time and no plays, because the import skips it.
    """
    source = _open(path)
    try:
        _check_schema(source, path)
        markers = source.execute(
            "SELECT game_id, fetched_ts, play_count FROM nhl_play_fetches ORDER BY game_id"
        ).fetchall()
        for game_id, stamp, count in markers:
            plays, fault = _plays(source, game_id)
            when = None if stamp is None else str(stamp)
            known = count if isinstance(count, int) else None
            yield SourceGame(str(game_id), fetch_time(stamp), when, known, plays, fault)
        orphans = source.execute(
            "SELECT DISTINCT game_id FROM nhl_plays p WHERE NOT EXISTS"
            " (SELECT 1 FROM nhl_play_fetches f WHERE f.game_id = p.game_id) ORDER BY game_id"
        ).fetchall()
        for (game_id,) in orphans:
            yield SourceGame(str(game_id), None, None, None, ())
    finally:
        source.close()
