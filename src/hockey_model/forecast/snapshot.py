"""The rows that a prediction reads, copied out of a store and loaded back into memory (#36).

A table with many reads of one key keeps the rows that the views select. The rows stay in row
order, because two readers break a tie by row order. Design: docs/design/artifact-provenance.md
"""

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from hockey_model.store.db import SCHEMA_VERSION
from hockey_model.store.reads import injury_snapshot_before
from hockey_model.store.timestamps import iso_utc

_STORE = Path(__file__).parent.parent / "store"

# The rows of one table that a store held at ``:bound``, as row ids.
_LATEST = (
    "SELECT t.rowid FROM {table} t JOIN (SELECT {key}, MAX(fetched_at) AS latest FROM {table}"
    " WHERE fetched_at <= :bound{only} GROUP BY {key}) n USING ({key})"
    " WHERE t.fetched_at = n.latest"
)
_FINAL = " AND state IN ('FINAL', 'OFF')"
_ROWS_AT_BOUND = {
    # A newer read that is not final does not hide the final result, as in the views.
    "games": _LATEST.format(table="games", key="game_id", only="")
    + " UNION "
    + _LATEST.format(table="games", key="game_id", only=_FINAL),
    "players": _LATEST.format(table="players", key="nhl_id", only=""),
    "goalie_games": "SELECT rowid FROM goalie_games WHERE fetched_at <= :bound",
    "mp_team_games": _LATEST.format(table="mp_team_games", key="game_id, team", only=""),
    "mp_goalie_games": _LATEST.format(table="mp_goalie_games", key="game_id, nhl_id", only=""),
    "starter_reads": "SELECT rowid FROM starter_reads WHERE fetched_at <= :bound"
    " AND game_id IN (SELECT value FROM json_each(:games))",
}
# At one cutoff, the staleness checks read the newest good read of each URL and the failures
# that came after it.
_SOURCE_ROWS = (
    "WITH r AS (SELECT rowid AS id, source, url, ok,"
    " ROW_NUMBER() OVER (PARTITION BY source, url ORDER BY fetched_at DESC, rowid DESC) AS pos,"
    " ROW_NUMBER() OVER (PARTITION BY source, url, ok ORDER BY fetched_at DESC, rowid DESC)"
    " AS pos_of_kind FROM source_reads WHERE fetched_at < :cutoff),"
    " good AS (SELECT source, url, pos AS good_pos FROM r WHERE ok = 1 AND pos_of_kind = 1)"
    " SELECT r.id FROM r LEFT JOIN good g ON g.source = r.source AND g.url = r.url"
    " WHERE (r.ok = 1 AND r.pos_of_kind = 1)"
    " OR (r.ok = 0 AND (g.good_pos IS NULL OR r.pos < g.good_pos))"
)
SNAPSHOT_TABLES = (*_ROWS_AT_BOUND, "injury_reads", "source_reads")


def _ids(conn: sqlite3.Connection, query: str, values: dict[str, Any]) -> set[int]:
    return {row_id for (row_id,) in conn.execute(query, values)}


def _injury_ids(conn: sqlite3.Connection, cutoffs: Sequence[datetime]) -> set[int]:
    """Return the rows of the injury list that each cutoff uses."""
    stamps = (injury_snapshot_before(conn, cutoff) for cutoff in cutoffs)
    found = sorted({iso_utc(stamp) for stamp in stamps if stamp is not None})
    return _ids(
        conn,
        "SELECT rowid FROM injury_reads WHERE fetched_at IN (SELECT value FROM json_each(:at))",
        {"at": json.dumps(found)},
    )


def _table(conn: sqlite3.Connection, name: str, ids: set[int]) -> dict[str, Any]:
    cursor = conn.execute(
        f"SELECT * FROM {name} WHERE rowid IN (SELECT value FROM json_each(?)) ORDER BY rowid",
        (json.dumps(sorted(ids)),),
    )
    columns = [column[0] for column in cursor.description]
    return {"columns": columns, "rows": [list(row) for row in cursor]}


def take_snapshot(
    conn: sqlite3.Connection,
    game_ids: Sequence[int],
    cutoffs: Sequence[datetime],
    bound: datetime,
) -> dict[str, Any]:
    """Return the tables that a prediction of ``game_ids`` at ``cutoffs`` reads.

    ``bound`` is the newest fetch time that counts. ``LATEST_GAME`` keeps the rows of now.
    """
    values = {"bound": iso_utc(bound), "games": json.dumps(list(game_ids))}
    ids = {name: _ids(conn, query, values) for name, query in _ROWS_AT_BOUND.items()}
    ids["injury_reads"] = _injury_ids(conn, cutoffs)
    ids["source_reads"] = set()
    for cutoff in sorted(set(cutoffs)):
        ids["source_reads"] |= _ids(conn, _SOURCE_ROWS, {"cutoff": iso_utc(cutoff)})
    return {name: _table(conn, name, ids[name]) for name in SNAPSHOT_TABLES}


def load_snapshot(tables: dict[str, Any]) -> sqlite3.Connection:
    """Return a store in memory that holds the rows of ``tables``. The caller closes it."""
    conn = sqlite3.connect(":memory:")
    try:
        _fill(conn, tables)
    except BaseException:
        conn.close()
        raise
    return conn


def _fill(conn: sqlite3.Connection, tables: dict[str, Any]) -> None:
    conn.executescript((_STORE / "schema.sql").read_text(encoding="utf-8"))
    conn.executescript((_STORE / "views.sql").read_text(encoding="utf-8"))
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    for name in SNAPSHOT_TABLES:
        known = [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]
        columns, rows = tables[name]["columns"], tables[name]["rows"]
        if columns != known:
            raise ValueError(f"the columns of {name} are {columns}, and this code has {known}")
        marks = ",".join("?" * len(known))
        conn.executemany(f"INSERT INTO {name} VALUES ({marks})", rows)
