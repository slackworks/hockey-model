"""Import the plays that a sportsbettr store kept, as observations of this store (#35).

sportsbettr keeps each play of the play-by-play feed and one fetch time for each game. An import
writes one observation of ``nhl_pbp`` for each game, with the source fetch time in ``fetched_at``
and the time of the import in ``observation_imports``, so the two times never mix. The parsed
rows hold no owner team and no roster, because sportsbettr kept neither. A game with no valid
fetch time stays in the source and is named, and the import never invents a time. The import
never changes the source store (``store/sportsbettr_source.py``). A second import of the same
store adds nothing.
Design: docs/design/pbp-shift-dataset.md
"""

import hashlib
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from hockey_model.sources.nhl_events import PbpRows, pbp_url
from hockey_model.sources.shape_errors import SourceParseError, SourceShapeError
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER, parse_plays
from hockey_model.store.archive import OK, SHAPE_ERROR, Fetch, canonical_bytes, record_observation
from hockey_model.store.db import StoreError
from hockey_model.store.event_writes import write_pbp
from hockey_model.store.refresh_nhl import describe
from hockey_model.store.source_reads import NHL_PBP
from hockey_model.store.sportsbettr_source import MAX_BODY_BYTES, SourceGame
from hockey_model.store.timestamps import iso_utc

ORIGIN = "sportsbettr:nhl_plays"
# An NHL game id is ten ASCII digits. \d would also accept other scripts.
_GAME_ID = re.compile(r"[0-9]{10}")
IMPORTED, ALREADY, REFUSED, SKIPPED = "imported", "already", "refused", "skipped"


@dataclass(frozen=True, slots=True)
class ImportReport:
    """What an import did. A skipped game stays in the source store, and its reason is named.

    ``refused_games`` and ``skipped_games`` name every such game with its reason. A refused game
    that an earlier import stored is counted as refused again, so a rerun does not hide it.
    """

    path: str
    games: int
    imported: int
    already_imported: int
    refused: int
    skipped: int
    refused_games: tuple[str, ...]
    skipped_games: tuple[str, ...]
    notes: tuple[str, ...]


def _require_aware(game: SourceGame) -> None:
    """Raise naming the game when its fetch time has no timezone (sportsbettr#1455)."""
    moment = game.fetched_at
    if moment is not None and moment.tzinfo is None:
        raise StoreError(
            f"import game {game.game_id}: source time {game.source_time!r} has no timezone; "
            "pass a UTC datetime"
        )


def _skip_reason(game: SourceGame, imported_at: datetime) -> str | None:
    """Return why the import leaves ``game`` in the source store, or None when it is imported."""
    if _GAME_ID.fullmatch(game.game_id) is None:
        return f"the game id {game.game_id!r} is not ten digits"
    if game.fault is not None:
        return game.fault
    if game.fetched_at is None:
        if game.source_time is None:
            return "the source holds no fetch marker"
        return f"the source holds no valid fetch time ({game.source_time!r})"
    if game.fetched_at > imported_at:
        return f"the fetch time {game.fetched_at.isoformat()} is after the time of the import"
    if not game.plays:
        return "the source holds no play"
    if game.play_count != len(game.plays):
        return f"the source recorded {game.play_count} plays and holds {len(game.plays)}"
    return None


def _existing(conn: sqlite3.Connection, fetch: Fetch, sha256: str) -> tuple[str, str | None] | None:
    """Return the status and the error of the stored import of the same plays, or None."""
    row = conn.execute(
        "SELECT status, error FROM observations WHERE source = ? AND key = ? AND fetched_at = ?"
        " AND sha256 = ? AND parser = ?",
        (fetch.source, fetch.key, iso_utc(fetch.fetched_at), sha256, fetch.parser),
    ).fetchone()
    return None if row is None else (row[0], row[1])


def _write(
    conn: sqlite3.Connection,
    fetch: Fetch,
    rows: PbpRows | None,
    source_time: str | None,
    imported_at: datetime,
) -> str:
    """Write one game in one transaction. Return ``imported``, ``already``, or ``refused``."""
    sha256 = hashlib.sha256(fetch.body or b"").hexdigest()
    if not conn.in_transaction:
        # The check for an earlier import and the write must not run in two transactions that
        # another writer can slip between.
        conn.execute("BEGIN IMMEDIATE")
    with conn:
        known = _existing(conn, fetch, sha256)
        if known is not None:
            return REFUSED if known[0] == SHAPE_ERROR else ALREADY
        obs_id = record_observation(conn, fetch)
        conn.execute(
            "INSERT INTO observation_imports (obs_id, imported_at, origin, source_time)"
            " VALUES (?,?,?,?)",
            (obs_id, iso_utc(imported_at), ORIGIN, source_time),
        )
        if rows is not None:
            write_pbp(conn, obs_id, rows)
    return REFUSED if rows is None else IMPORTED


def _import_game(
    conn: sqlite3.Connection, game: SourceGame, imported_at: datetime
) -> tuple[str, str]:
    """Import one game. Return the outcome and its detail: the error of a refusal, else empty."""
    payload = {"plays": list(game.plays)}
    body = canonical_bytes(payload)
    if len(body) > MAX_BODY_BYTES:
        return SKIPPED, f"the plays make {len(body)} bytes, over the {MAX_BODY_BYTES} of one read"
    status, error, rows = OK, None, None
    try:
        rows = parse_plays(payload, int(game.game_id))
    except (SourceParseError, SourceShapeError) as exc:
        status, error = SHAPE_ERROR, str(exc)
    when = cast(datetime, game.fetched_at)  # _skip_reason has rejected a game with no time
    url = pbp_url(int(game.game_id))
    fetch = Fetch(NHL_PBP, url, when, status, IMPORT_PARSER, game.game_id, body, error)
    try:
        outcome = _write(conn, fetch, rows, game.source_time, imported_at)
    except sqlite3.Error as exc:
        raise StoreError(
            f"import game {game.game_id}: cannot write the observation ({exc}); the game was "
            "rolled back, and a second import resumes at this game"
        ) from exc
    return outcome, error or ""


def import_games(
    conn: sqlite3.Connection, games: Iterable[SourceGame], imported_at: datetime, path: str = ""
) -> ImportReport:
    """Import ``games`` into the store. Each game is one transaction, so a rerun resumes."""
    counts = {IMPORTED: 0, ALREADY: 0}
    refused: list[str] = []
    skipped: list[str] = []
    total = 0
    for game in games:
        total += 1
        _require_aware(game)
        reason = _skip_reason(game, imported_at)
        outcome, detail = (SKIPPED, reason) if reason else _import_game(conn, game, imported_at)
        if outcome == SKIPPED:
            skipped.append(f"{game.game_id}: {detail}")
        elif outcome == REFUSED:
            refused.append(f"{game.game_id}: {detail}")
        else:
            counts[outcome] += 1
    notes = tuple(
        f"{label} {len(names)} game(s) {tail}: {describe(names)}"
        for label, tail, names in (
            ("skipped", "that stay in the source store", skipped),
            ("refused", "that the parser rejects, stored with no rows", refused),
        )
        if names
    )
    return ImportReport(
        path,
        total,
        counts[IMPORTED],
        counts[ALREADY],
        len(refused),
        len(skipped),
        tuple(refused),
        tuple(skipped),
        notes,
    )
