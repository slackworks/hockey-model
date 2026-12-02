#!/usr/bin/env python3
"""Write the research report of the strength rates (#41).

The script opens the store read-only and writes ``<out>.json`` and ``<out>.md``.
The pre-registration is in docs/design/strength-rates.md.

Usage: uv run python3 scripts/research/strength_rates.py --db PATH --out docs/research/NAME
"""

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.backtest.strength_eval import AGGREGATE_GRID, STRENGTH_GRID
from hockey_model.backtest.strength_report import CANDIDATES, evaluate_strength
from hockey_model.sources.moneypuck import MONEYPUCK_CREDIT

TABLES = (
    "games",
    "observations",
    "stints",
    "event_status",
    "pbp_events",
    "mp_team_games",
)
_NO_FETCH_TIME = {"stints", "pbp_events", "event_status"}


def fingerprint(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Return the row count, and the newest time where one exists, of each table read."""
    found = {}
    for table in TABLES:
        column = "checked_at" if table == "event_status" else "fetched_at"
        timed = table == "event_status" or table not in _NO_FETCH_TIME
        newest = f"MAX({column})" if timed else "NULL"
        count, last = conn.execute(f"SELECT COUNT(1), {newest} FROM {table}").fetchone()
        found[table] = {"rows": count, "newest": last}
    return found


# Each of these views groups its whole table again for every read, and the evaluation reads
# them for every game. A temporary table of the same name holds the same rows, with an index.
SNAPSHOTS = {
    "latest_final_games": ("game_id", "start_utc"),
    "latest_mp_team_games": ("team, game_id",),
    "latest_mp_goalie_games": ("nhl_id, game_id",),
}


def snapshot_views(conn: sqlite3.Connection) -> None:
    """Shadow each view of ``SNAPSHOTS`` with a temporary table. The store does not change."""
    for view, indexes in SNAPSHOTS.items():
        conn.execute(f"CREATE TEMP TABLE {view} AS SELECT * FROM main.{view}")
        for number, columns in enumerate(indexes):
            conn.execute(f"CREATE INDEX temp.{view}_{number} ON {view} ({columns})")


def code_commit() -> str:
    """Return the commit of the code, with ``-dirty`` when a tracked file differs from it."""
    done = subprocess.run(
        ["git", "describe", "--always", "--abbrev=12", "--dirty", "--exclude=*"],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _interval(entry: dict[str, Any]) -> str:
    low, high = entry["interval"]
    return f"{entry['mean_difference']:+.5f} [{low:+.5f}, {high:+.5f}]"


def _verdict(entry: dict[str, Any]) -> str:
    return "supported" if entry["interval"][1] < 0 else "not supported"


def _goal_lines(label: str, goals: dict[str, Any]) -> list[str]:
    lines = [
        f"### {label} ({goals['games']} games)",
        "",
        "| Estimator | Log score per game | Mean forecast | Mean observed | 80% coverage | Width |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, e in goals["estimators"].items():
        lines.append(
            f"| `{name}` | {e['log_score']:.5f} | {e['mean_forecast']:.3f} "
            f"| {e['mean_observed']:.3f} | {e['coverage']:.3f} | {e['width']:.2f} |"
        )
    lines += ["", "| Paired difference | Mean and 95% interval |", "| --- | --- |"]
    for key in ("strength_minus_v1", "strength_minus_aggregate", "aggregate_minus_v1"):
        lines.append(f"| `{key}` | {_interval(goals[key])} |")
    return [*lines, ""]


def _win_lines(label: str, wins: dict[str, Any]) -> list[str]:
    lines = [
        f"### {label} ({wins['games']} games)",
        "",
        f"The reference `xg_form,rest` has a log loss of {wins['reference_log_loss']:.5f}.",
        "",
        "| Candidate | Log loss | Difference and 95% interval |",
        "| --- | --- | --- |",
    ]
    for names in CANDIDATES:
        entry = wins["candidates"][",".join(names)]
        lines.append(f"| `{','.join(names)}` | {entry['log_loss']:.5f} | {_interval(entry)} |")
    return [*lines, ""]


def _coverage_lines(coverage: dict[str, Any]) -> list[str]:
    lines = [
        "| Season | Scored games | Fallback games | Games with strength totals | Left out |",
        "| --- | --- | --- | --- | --- |",
    ]
    for season, row in coverage.items():
        left = (
            ", ".join(f"{reason}: {count}" for reason, count in row["excluded"].items()) or "none"
        )
        lines.append(
            f"| {season} | {row['scored_games']} | {row['fallback_games']} "
            f"| {row['strength_games']} | {left} |"
        )
    return [*lines, ""]


def _setting_lines(settings: dict[str, Any]) -> list[str]:
    lines = [
        "| Estimator | Window (games) | EV prior (s) | Special-teams prior (s) | Selection score |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, s in settings.items():
        lines.append(
            f"| `{name}` | {s['window']} | {s['k_ev']:.0f} | {s['k_st']:.0f} "
            f"| {s['selection_log_score']:.5f} |"
        )
    return [*lines, ""]


def edge_notes(settings: dict[str, Any]) -> list[str]:
    """Return one line for each chosen value that sits at an end of its grid."""
    found = []
    for name, grid in (("strength", STRENGTH_GRID), ("aggregate", AGGREGATE_GRID)):
        for field in ("window", "k_ev", "k_st"):
            values = sorted({getattr(s, field) for s in grid})
            if name in settings and len(values) > 1:
                chosen = settings[name][field]
                if chosen in (values[0], values[-1]):
                    found.append(
                        f"- `{name}` chose `{field}` = {chosen:g}, at an end of its grid. "
                        "A value outside the grid can score better, and this run did not try one."
                    )
    return found


def split_reading(goals: dict[str, Any]) -> str:
    """Return what the control says about the goal result."""
    if _verdict(goals["strength_minus_aggregate"]) == "supported":
        return "The split beats the control, so strength classes add to the goal forecast."
    if _verdict(goals["strength_minus_v1"]) == "supported":
        return (
            "The control has one class and the same estimator, and the split does not beat it. "
            "The gain against `v1` therefore does not come from the strength split."
        )
    return "The split does not beat the control or `v1`."


def markdown(result: dict[str, Any]) -> str:
    """Return the report. It states a negative result in the same form as a positive one."""
    goals, wins = result["goals"], result["wins"]
    main = wins["primary"]["candidates"]
    verdicts = [
        f"- Goal forecasts against `v1`: {_verdict(goals['primary']['strength_minus_v1'])}.",
        "- Goal forecasts against the `aggregate` control: "
        f"{_verdict(goals['primary']['strength_minus_aggregate'])}.",
        *(
            f"- Win probabilities, `{','.join(names)}`: {_verdict(main[','.join(names)])}."
            for names in CANDIDATES
        ),
    ]
    lines = [
        "# Strength rates against the aggregate form (#41)",
        "",
        "This report is exploratory. Earlier work inspected every scored season, so no result "
        "here promotes a feature.",
        f"Code commit: `{result['commit']}`.",
        "Method and pre-registration: [strength-rates.md](../design/strength-rates.md).",
        "The numbers and the store fingerprint are in the JSON file beside this report.",
        "",
        "## Result",
        "",
        "A negative difference favors the first name. The rule reads 2022-23 through 2025-26.",
        "",
        *verdicts,
        "",
        split_reading(goals["primary"]),
        "No production feature changes.",
        "",
        "## Settings chosen on the selection seasons",
        "",
        *_setting_lines(result["settings"]),
        *edge_notes(result["settings"]),
        "",
        "## Goal forecasts",
        "",
        *_goal_lines("Primary: 2022-23 through 2025-26", goals["primary"]),
        *_goal_lines("All exploration seasons", goals["all"]),
        "## Win probabilities",
        "",
        *_win_lines("Primary: 2022-23 through 2025-26", wins["primary"]),
        *_win_lines("All exploration seasons", wins["all"]),
        "## Coverage",
        "",
        *_coverage_lines(result["coverage"]),
        "## Limits",
        "",
        "- The strength rates count goals. The `v1` form counts MoneyPuck expected goals, which "
        "come from the MoneyPuck model of today. The `aggregate` control isolates the split.",
        "- Only reconciled games feed a rate. A season with many incomplete games has a thinner "
        "history.",
        f"- {MONEYPUCK_LEAK_NOTE}",
        f"- {MONEYPUCK_CREDIT}",
        "- Class times are league means, so no forecast uses the penalties of its own game.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation and write both files."""
    parser = argparse.ArgumentParser(
        description="Write the research report of the strength rates (#41)."
    )
    parser.add_argument("--db", type=Path, required=True, help="the store, opened read-only")
    parser.add_argument("--out", type=Path, required=True, help="the report path, with no suffix")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        print(f"strength report: no store at {args.db}; give --db a store file", file=sys.stderr)
        return 2
    conn = sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        found = {"commit": code_commit(), "store": fingerprint(conn)}
        snapshot_views(conn)
        result = {**found, **evaluate_strength(conn)}
    finally:
        conn.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    args.out.with_suffix(".md").write_text(markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
