"""The published contract of the backtest files: the JSON schema, its version, and the CSV columns.

A reader outside the package joins the ``backtest-games-YYYY-MM-DD.csv`` release asset to market
prices (#408). The schema file sits beside this module and ships in the wheel.
``docs/design/report-contract.md`` says when ``BACKTEST_SCHEMA_VERSION`` changes.
"""

import csv
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hockey_model.backtest.runner import BacktestReport
from hockey_model.json_schema import packaged_schema, read_json_object, validate_json
from hockey_model.types import HockeyModelError

BACKTEST_SCHEMA_VERSION = 1
BACKTEST_SCHEMA_FILE = "backtest_report.schema.json"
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


def check_games_header(path: Path) -> None:
    """Raise ``HockeyModelError`` unless the header of the CSV is ``GAMES_CSV_COLUMNS``."""
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            header = tuple(next(csv.reader(handle), ()))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise HockeyModelError(
            f"backtest-check: cannot read the games CSV {path}: {error}; "
            "pass the file that `backtest --games-out` wrote"
        ) from error
    if header != GAMES_CSV_COLUMNS:
        raise HockeyModelError(
            f"backtest-check: the columns of {path} are {','.join(header)!r}, not "
            f"{','.join(GAMES_CSV_COLUMNS)!r}; build the file again with `backtest --games-out`"
        )


def check_backtest_files(report_path: Path, games_path: Path) -> dict[str, Any]:
    """Check the two backtest files of one day. Return the version and the columns that passed."""
    check_backtest(read_json_object(report_path, "backtest-check", "backtest report"))
    check_games_header(games_path)
    return {"schema_version": BACKTEST_SCHEMA_VERSION, "columns": list(GAMES_CSV_COLUMNS)}
