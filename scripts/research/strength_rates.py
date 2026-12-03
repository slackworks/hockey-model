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
from hockey_model.store.db import SCHEMA_VERSION

# The tables that the evaluation reads, with the column that dates a row where one exists.
TABLES = {
    "games": "fetched_at",
    "observations": "fetched_at",
    "stints": None,
    "event_status": "checked_at",
    "pbp_events": None,
    "mp_team_games": "fetched_at",
}
REPOSITORY = Path(__file__).resolve().parents[2]


def fingerprint(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Return the row count, and the newest time where one exists, of each table read."""
    found = {}
    for table, column in TABLES.items():
        newest = f"MAX({column})" if column else "NULL"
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


def code_commit(repository: Path = REPOSITORY) -> str:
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


def check_schema(conn: sqlite3.Connection) -> None:
    """Raise unless the store has the schema of this code, whose views the reads trust."""
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    found = None if row is None else row[0]
    if found != SCHEMA_VERSION:
        raise RuntimeError(
            f"read the store: it has schema version {found}, and this code reads "
            f"{SCHEMA_VERSION}; run hockey-model store upgrade"
        )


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


_COVERAGE_COLUMNS = (
    ("scored_games", "Scored"),
    ("strength_games", "With strength totals"),
    ("fallback_games", "Fallback"),
    ("fallback_no_league", "Of them, no league values"),
    ("v1_substituted", "`v1` without MoneyPuck"),
    ("reference_imputed", "Reference features imputed"),
)


def _coverage_lines(coverage: dict[str, Any]) -> list[str]:
    titles = [title for _, title in _COVERAGE_COLUMNS]
    header = ["Season", *titles, "`other` time", "Left out"]
    lines = [
        f"| {' | '.join(header)} |",
        f"| {' | '.join('---' for _ in header)} |",
    ]
    for season, row in coverage.items():
        left = (
            ", ".join(f"{reason}: {count}" for reason, count in row["excluded"].items()) or "none"
        )
        share = row["other_share"]
        cells = [
            season,
            *(str(row[key]) for key, _ in _COVERAGE_COLUMNS),
            "-" if share is None else f"{share:.4%}",
            left,
        ]
        lines.append(f"| {' | '.join(cells)} |")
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
        return (
            "The split with league mean class times beats the control, so it adds to the goal "
            "forecast."
        )
    if _verdict(goals["strength_minus_v1"]) == "supported":
        return (
            "The split with league mean class times does not beat the control. The gain against "
            "`v1` is therefore not shown to come from the split."
        )
    return "The split with league mean class times does not beat the control or `v1`."


# The split and the control differ in more than the classes, so every result names the scope.
SCOPE = (
    "Every `strength` result is for split rates with league mean class times. The split gives "
    "each team the same power play and penalty kill time. The `aggregate` control divides all "
    "the goals of a team by all its time, so it keeps how much of that time each team has. Rates "
    "with the class times of each team are not tested here (#57)."
)


def _balance_cell(group: dict[str, Any] | None) -> str:
    if group is None:
        return "-"
    return f"{group['penalties']:.2f} / {group['advantage_share']:.2%} ({group['games']})"


def _balance_lines(balance: dict[str, Any]) -> list[str]:
    pooled = balance["pooled"]
    difference = pooled["penalty_difference"]
    summary = "A group is too small for a difference."
    if difference is not None:
        summary = (
            f"Over all seasons, a reconciled game has {difference:+.2f} penalties against an "
            f"incomplete one, with a standard error of {pooled['penalty_difference_se']:.2f}."
        )
    rows = [*balance["seasons"].items(), ("All", pooled)]
    return [
        "## Reconciled and incomplete games",
        "",
        "This comparison was added after the first scores, for a question of the review. It reads "
        "the play-by-play alone. Each cell is penalties per game / share of events with unequal "
        "skaters (games).",
        "",
        summary,
        "",
        "| Season | Reconciled | Incomplete |",
        "| --- | --- | --- |",
        *(
            f"| {season} | {_balance_cell(row['reconciled'])} "
            f"| {_balance_cell(row['incomplete'])} |"
            for season, row in rows
        ),
        "",
    ]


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
        SCOPE,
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
        *_balance_lines(result["balance"]),
        "## Limits",
        "",
        "- The strength rates count goals. The `v1` form counts MoneyPuck expected goals, which "
        "come from the MoneyPuck model of today. The `aggregate` control isolates the split.",
        "- Only reconciled games feed a rate. A season with many incomplete games has a thinner "
        "history.",
        f"- {MONEYPUCK_LEAK_NOTE}",
        f"- {MONEYPUCK_CREDIT}",
        "- Class times are league means, so no forecast uses the penalties of its own game, "
        "and no team keeps its own special teams time.",
    ]
    return "\n".join(lines) + "\n"


def run(db: Path) -> dict[str, Any]:
    """Return the evaluation of the store at ``db``, read as one snapshot."""
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        check_schema(conn)
        # One read transaction, so the fingerprint describes the rows that the scores used.
        conn.execute("BEGIN")
        found = {"commit": code_commit(), "store": fingerprint(conn)}
        snapshot_views(conn)
        return {**found, **evaluate_strength(conn)}
    finally:
        conn.close()


def write_report(result: dict[str, Any], out: Path) -> None:
    """Write ``<out>.json`` and ``<out>.md``. Both texts exist before either file changes."""
    numbers = json.dumps(result, indent=2, allow_nan=False) + "\n"
    text = markdown(result)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.parent.joinpath(f"{out.name}.json").write_text(numbers)
    out.parent.joinpath(f"{out.name}.md").write_text(text)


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
    if args.out.suffix or args.out.is_dir():
        print(
            f"strength report: --out {args.out} has a suffix or names a folder; give a file "
            "name with no suffix",
            file=sys.stderr,
        )
        return 2
    write_report(run(args.db), args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
