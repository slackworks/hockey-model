"""The parts that every research report script shares (H4 of docs/design/research-harness.md).

A report names the code commit and the fingerprint of the store that it read, and writes a
JSON file and a Markdown file side by side.
"""

import argparse
import json
import sqlite3
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hockey_model.backtest.units import read_only_uri
from hockey_model.store.db import SCHEMA_VERSION


def report_args(
    argv: Sequence[str] | None, name: str, description: str
) -> argparse.Namespace | None:
    """Return ``--db`` and ``--out`` of the report script ``name``.

    A store that is not a file, and an output name with a suffix, give None after a message
    on standard error. The script then ends with the usage status 2.
    """
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--db", type=Path, required=True, help="the store, opened read-only")
    parser.add_argument("--out", type=Path, required=True, help="the report path, with no suffix")
    args = parser.parse_args(argv)
    problem = None
    if not args.db.is_file():
        problem = f"no store at {args.db}; give --db a store file"
    elif args.out.suffix or args.out.is_dir():
        problem = (
            f"--out {args.out} has a suffix or names a folder; give a file name with no suffix"
        )
    if problem is None:
        return args
    print(f"{name}: {problem}", file=sys.stderr)
    return None


def check_schema(conn: sqlite3.Connection) -> None:
    """Raise unless the store has the schema of this code, whose views the reads trust."""
    try:
        row = conn.execute("SELECT version FROM schema_version").fetchone()
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(
            f"read the store: cannot read its schema version ({exc}); give --db a "
            "hockey-model store file"
        ) from exc
    found = None if row is None else row[0]
    if found != SCHEMA_VERSION:
        raise RuntimeError(
            f"read the store: it has schema version {found}, and this code reads "
            f"{SCHEMA_VERSION}; run hockey-model store upgrade"
        )


def open_snapshot(db: Path) -> sqlite3.Connection:
    """Open the store read-only, with one read transaction for the whole report.

    The fingerprint then describes the rows that the scores used.
    """
    conn = sqlite3.connect(read_only_uri(db.resolve()), uri=True)
    try:
        # The schema read is the first read of the transaction, so a store upgrade cannot
        # land between the check and the report reads.
        conn.execute("BEGIN")
        check_schema(conn)
    except Exception:
        conn.close()
        raise
    return conn


def fingerprint(
    conn: sqlite3.Connection, tables: Mapping[str, str | None]
) -> dict[str, dict[str, Any]]:
    """Return the row count, and the newest time where one exists, of each table read.

    ``tables`` maps a table to the column that dates a row, or to None. A name that is not
    one identifier raises ``ValueError``, because a name goes into the query text.
    """
    found = {}
    for table, column in tables.items():
        for name in (table, column):
            if name is not None and not name.isidentifier():
                raise ValueError(
                    f"fingerprint the store: {name!r} is not a table or column name; pass "
                    "one identifier for each"
                )
        newest = f"MAX({column})" if column else "NULL"
        count, last = conn.execute(f"SELECT COUNT(1), {newest} FROM {table}").fetchone()
        found[table] = {"rows": count, "newest": last}
    return found


def code_commit(repository: Path) -> str:
    """Return the commit of the code, with ``-dirty`` when a tracked file differs from it."""
    command = ["git", "describe", "--always", "--abbrev=12", "--dirty", "--exclude=*"]
    try:
        done = subprocess.run(command, cwd=repository, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        reason = getattr(exc, "stderr", None) or str(exc)
        raise RuntimeError(
            f"read the code commit of {repository}: {reason.strip()}; run the script from a "
            "git checkout of hockey-model"
        ) from exc
    return done.stdout.strip()


def grid_edges(
    chosen: Mapping[str, float], grid: Mapping[str, Sequence[float]]
) -> list[tuple[str, float]]:
    """Return each ``(name, value)`` of ``chosen`` that sits at an end of its grid.

    A grid with one value names no end. The order is the order of ``grid``.
    """
    found = []
    for name, values in grid.items():
        edges = sorted(set(values))
        if name in chosen and len(edges) > 1 and chosen[name] in (edges[0], edges[-1]):
            found.append((name, chosen[name]))
    return found


def write_files(result: Mapping[str, Any], text: str, out: Path) -> None:
    """Write ``<out>.json`` and ``<out>.md``.

    The JSON text exists before either file changes, so a value that JSON cannot hold leaves
    both files as they were.
    """
    numbers = json.dumps(result, indent=2, allow_nan=False) + "\n"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.parent.joinpath(f"{out.name}.json").write_text(numbers)
    out.parent.joinpath(f"{out.name}.md").write_text(text)
