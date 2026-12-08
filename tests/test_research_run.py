"""Tests of the parts that the research report scripts share."""

import json
import sqlite3
from pathlib import Path

import pytest

from hockey_model.backtest import research_run
from hockey_model.backtest.research_run import (
    check_schema,
    fingerprint,
    grid_edges,
    open_snapshot,
    report_args,
    write_files,
)
from hockey_model.store.db import connect


def test_the_arguments_name_a_store_and_an_output(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    db.touch()

    args = report_args(["--db", str(db), "--out", str(tmp_path / "report")], "a report", "d")

    assert args is not None
    assert (args.db, args.out) == (db, tmp_path / "report")


def test_a_missing_store_is_named(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    argv = ["--db", str(tmp_path / "none.db"), "--out", str(tmp_path / "report")]

    assert report_args(argv, "a report", "d") is None
    assert "a report: no store at" in capsys.readouterr().err


def test_a_store_of_another_schema_is_refused(store: sqlite3.Connection) -> None:
    check_schema(store)
    store.execute("UPDATE schema_version SET version = 1")

    with pytest.raises(RuntimeError, match="schema version 1"):
        check_schema(store)


def test_a_snapshot_cannot_write(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    connect(db).close()

    conn = open_snapshot(db)
    try:
        assert conn.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM games")
    finally:
        conn.close()


def test_a_store_of_another_schema_gives_no_snapshot(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    held = connect(db)
    held.execute("UPDATE schema_version SET version = 1")
    held.commit()
    held.close()

    with pytest.raises(RuntimeError, match="schema version 1"):
        open_snapshot(db)


def test_the_fingerprint_reads_the_newest_time_where_a_column_dates_a_row(
    store: sqlite3.Connection,
) -> None:
    store.execute("INSERT INTO players VALUES (1, 'A', 'C', 'TOR', '2026-01-02')")
    store.execute("INSERT INTO players VALUES (2, 'B', 'C', 'TOR', '2026-01-01')")

    found = fingerprint(store, {"players": "fetched_at", "stints": None})

    assert found == {
        "players": {"rows": 2, "newest": "2026-01-02"},
        "stints": {"rows": 0, "newest": None},
    }


def test_the_files_stand_beside_each_other(tmp_path: Path) -> None:
    write_files({"a": 1}, "# A\n", tmp_path / "out" / "report")

    assert json.loads((tmp_path / "out" / "report.json").read_text()) == {"a": 1}
    assert (tmp_path / "out" / "report.md").read_text() == "# A\n"


def test_a_file_with_no_schema_version_table_names_the_fix(tmp_path: Path) -> None:
    db = tmp_path / "other.db"
    sqlite3.connect(db).close()

    with pytest.raises(RuntimeError, match="cannot read its schema version.*give --db"):
        open_snapshot(db)


def test_the_schema_check_is_inside_the_read_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "store.db"
    connect(db).close()
    seen: list[bool] = []
    monkeypatch.setattr(research_run, "check_schema", lambda conn: seen.append(conn.in_transaction))

    open_snapshot(db).close()

    assert seen == [True]


@pytest.mark.parametrize("tables", [{"games; --": None}, {"games": "x) FROM games --"}])
def test_a_name_that_is_not_an_identifier_is_refused(
    store: sqlite3.Connection, tables: dict[str, str | None]
) -> None:
    with pytest.raises(ValueError, match="is not a table or column name"):
        fingerprint(store, tables)


def test_the_grid_edges_name_a_value_at_an_end_and_no_other() -> None:
    grid = {"half_life": [1, 3, 21], "prior": [0, 4], "fixed": [5]}

    found = grid_edges({"half_life": 21, "prior": 4, "fixed": 5}, grid)

    assert found == [("half_life", 21), ("prior", 4)]
