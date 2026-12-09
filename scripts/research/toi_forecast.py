#!/usr/bin/env python3
"""Write the research report of the ice time forecast (#55).

The script opens the store read-only, runs the registered selection and the walk-forward
evaluation, and writes ``<out>.json`` and ``<out>.md``. It reads no season after 2025-26.
The pre-registration is in docs/design/toi-forecast.md.

Usage: uv run python3 scripts/research/toi_forecast.py --db PATH --out docs/research/NAME
"""

import sys
from pathlib import Path
from typing import Any

from hockey_model.backtest.research_run import (
    code_commit,
    fingerprint,
    open_snapshot,
    report_args,
    write_files,
)
from hockey_model.backtest.toi_report import markdown, toi_result
from hockey_model.game_model.seasons import ELO_BURN_IN, EXPLORATION
from hockey_model.player_model.usage import skater_games
from hockey_model.store.reads import LATEST_GAME

# The tables that the evaluation reads, with the column that dates a row where one exists.
TABLES = {
    "games": "fetched_at",
    "skater_games": "fetched_at",
    "players": "fetched_at",
    "observations": "fetched_at",
    "stints": None,
    "event_status": "checked_at",
}
REPOSITORY = Path(__file__).resolve().parents[2]


def run(db: Path) -> dict[str, Any]:
    """Return the report numbers of the store at ``db``, read as one snapshot."""
    conn = open_snapshot(db)
    try:
        found = {"commit": code_commit(REPOSITORY), "store": fingerprint(conn, TABLES)}
        games = skater_games(conn, (ELO_BURN_IN, EXPLORATION[1]), LATEST_GAME)
    finally:
        conn.close()
    return {**found, **toi_result(games)}


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation and write both files."""
    args = report_args(
        argv, "ice time report", "Write the research report of the ice time forecast (#55)."
    )
    if args is None:
        return 2
    result = run(args.db)
    write_files(result, markdown(result), args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
