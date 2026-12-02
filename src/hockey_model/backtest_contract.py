"""The published contract of the backtest files: the JSON schema, its version, and the CSV columns.

A reader outside the package joins the ``backtest-games-YYYY-MM-DD.csv`` release asset to market
prices (#408). The schema file sits beside this module and ships in the wheel.
``docs/design/report-contract.md`` says when ``BACKTEST_SCHEMA_VERSION`` changes.
"""

import csv
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hockey_model.backtest.runner import RECORDED_RUNS, BacktestReport
from hockey_model.json_schema import (
    check_schema,
    packaged_schema,
    read_json_object,
    validate_json,
)
from hockey_model.types import HockeyModelError

BACKTEST_SCHEMA_VERSION = 1
BACKTEST_SCHEMA_FILE = "backtest_report.schema.json"
# scripts/backtest-check.sh reads this code. A crash or a broken install keeps exit code 2.
BACKTEST_MISMATCH_EXIT = 3
# A literal list, so a renamed GameRecord field fails a test instead of changing the contract.
# The README names each column, so change both together.
GAMES_CSV_COLUMNS = ("game_id", "start", "home", "away", "run", "home_win_prob", "home_won")


def check_backtest(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is a backtest report of this schema version."""
    validate_json(payload, packaged_schema(BACKTEST_SCHEMA_FILE), BACKTEST_SCHEMA_FILE)


def backtest_payload(report: BacktestReport) -> dict[str, Any]:
    """Return the published JSON object of ``report``, checked against the schema."""
    payload = {"schema_version": BACKTEST_SCHEMA_VERSION, **asdict(report)}
    check_backtest(payload)
    return payload


def _read_csv(path: Path) -> list[list[str]]:
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            return list(csv.reader(handle, strict=True))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise HockeyModelError(
            f"backtest-check: cannot read the games CSV {path}: {error}; "
            "pass the file that `backtest --games-out` wrote"
        ) from error


def check_games_csv(path: Path, runs: Sequence[Mapping[str, Any]]) -> None:
    """Raise unless the CSV has the columns, whole rows, and the row count of each run.

    ``runs`` is the ``runs`` list of the backtest report that the same run wrote.
    """
    header, *rows = _read_csv(path) or [[]]
    if tuple(header) != GAMES_CSV_COLUMNS:
        raise HockeyModelError(
            f"backtest-check: the columns of {path} are {','.join(header)!r}, not "
            f"{','.join(GAMES_CSV_COLUMNS)!r}; build the file again with `backtest --games-out`"
        )
    width = len(GAMES_CSV_COLUMNS)
    broken = next((line for line, row in enumerate(rows, 2) if len(row) != width), None)
    if broken is not None:
        raise HockeyModelError(
            f"backtest-check: row {broken} of {path} does not have {width} values; "
            "build the file again with `backtest --games-out`"
        )
    expected = Counter({r["name"]: r["games"] for r in runs if r["name"] in RECORDED_RUNS})
    found = Counter(row[GAMES_CSV_COLUMNS.index("run")] for row in rows)
    if found != expected:
        raise HockeyModelError(
            f"backtest-check: {path} has the rows {dict(found)} for each run, and the report "
            f"counts {dict(expected)}; build both files again with one `backtest --games-out`"
        )


def check_backtest_files(report_path: Path, games_path: Path) -> dict[str, Any]:
    """Check the two backtest files of one day. Return the version and the columns that passed."""
    report = read_json_object(report_path, "backtest-check", "backtest report")
    try:
        check_backtest(report)
    except HockeyModelError as error:
        raise HockeyModelError(
            f"backtest-check: {report_path} does not match the contract: {error}. "
            "Run daily-prepare for the day again, which builds the files again"
        ) from error
    check_games_csv(games_path, report["runs"])
    return {"schema_version": BACKTEST_SCHEMA_VERSION, "columns": list(GAMES_CSV_COLUMNS)}


def backtest_check_command(report_path: Path, games_path: Path) -> tuple[dict[str, Any], int]:
    """Run ``backtest-check``. Return the payload and the exit code."""
    # A broken install or a bad schema raises here, so no caller asks for a rebuild for it.
    check_schema(packaged_schema(BACKTEST_SCHEMA_FILE), BACKTEST_SCHEMA_FILE)
    try:
        return check_backtest_files(report_path, games_path), 0
    except HockeyModelError as error:
        cause = error.__cause__
        # A missing file can be built again. A rebuild cannot fix a refused or failed read.
        if isinstance(cause, OSError) and not isinstance(cause, FileNotFoundError):
            raise
        print(f"error: {error}", file=sys.stderr)
        return {"error": str(error)}, BACKTEST_MISMATCH_EXIT
