"""Run the exploratory joint test of #78 and write its report and its game records.

Usage: uv run python3 scripts/research/market_gap_round.py --db PATH --out-dir DIR [--workers N]

The store is read only. ``report.json`` matches ``market_gap_round.schema.json``.
``games.csv`` has the columns of ``hockey-model backtest --games-out``. The runs are
``elo``, ``reference``, ``joint``, and ``joint_guess``. The protocol is in
``docs/research/2026-12-02-market-gap-round.md``.
"""

import argparse
import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from statistics import pstdev

from market_gap_coverage import check_inputs, goalie_row_gaps, input_coverage
from market_gap_data import (
    goalie_values,
    load_goalie_games,
    load_team_games,
    rating_values,
    starter_ids,
    xg_decay_values,
)
from market_gap_features import GoaliePrior
from market_gap_score import add_values, compare, ordered_games, walk_forward
from market_gap_tune import (
    RoundPlan,
    seasons_between,
    tune_goalie,
    tune_ratings,
    tune_recency,
)

from hockey_model.backtest.game_records import GameRecord, write_game_records
from hockey_model.backtest.shards import build_sharded
from hockey_model.backtest.units import open_read_only
from hockey_model.game_model.logistic import sigmoid
from hockey_model.game_model.seasons import SeasonPlan
from hockey_model.game_model.training import TrainingRow
from hockey_model.json_schema import validate_json
from hockey_model.sources.nhl import GameRow

SCHEMA = Path(__file__).with_name("market_gap_round.schema.json")
REFERENCE = ("xg_form", "rest")
JOINT = ("xg_decay", "rating_xg", "goalie_eb", "rest")
# Each arm names its features. ``joint`` is the one registered test; the rest are ablations.
ARMS = {
    "joint": JOINT,
    "recency": ("xg_decay", "rest"),
    "ratings_replace": ("rating_xg", "rest"),
    "ratings_add": ("xg_form", "rating_xg", "rest"),
    "goalie": ("xg_form", "goalie_eb", "rest"),
}
NEW_FEATURES = ("xg_decay", "rating_xg", "goalie_eb")


def _tune(rows: Sequence[TrainingRow], history: Mapping[str, list], plan: RoundPlan) -> dict:
    """Return the chosen settings. Tuning sees no row after the last tuning season."""
    teams = [t for t in history["teams"] if t.season <= plan.tune[1]]
    goalies = [g for g in history["goalies"] if g.season <= plan.tune[1]]
    return {
        "recency": tune_recency(rows, teams, plan),
        "ratings": tune_ratings(rows, teams, plan),
        "goalie": tune_goalie(goalies, plan),
    }


def _values(
    conn: sqlite3.Connection,
    games: Sequence[GameRow],
    history: Mapping[str, list],
    tuning: Mapping[str, dict],
    plan: RoundPlan,
) -> tuple[dict, dict, list[dict]]:
    """Return the new values of the actual run and of the guess run, and the input counts."""
    recency, ratings, goalie = tuning["recency"], tuning["ratings"], tuning["goalie"]
    decay = xg_decay_values(
        games, history["teams"], recency["half_life_games"], recency["prior_xg"]
    )
    fitted = rating_values(
        games, history["teams"], ridge=ratings["ridge"], half_life_days=ratings["half_life_days"]
    )
    prior = GoaliePrior(goalie["new_mean"], goalie["known_mean"], goalie["strength"])
    shared = {
        "xg_decay": decay,
        "rating_xg": {game_id: r.difference for game_id, r in fitted.items()},
    }

    scored = [g for g in games if g.season >= plan.scored[0]]
    runs, counts = {}, []
    for run, chosen in (("actual", games), ("guess", scored)):
        starters = starter_ids(conn, chosen, guess=run == "guess")
        values = goalie_values(
            chosen, starters, history["goalies"], prior, goalie["half_life_days"]
        )
        runs[run] = {**shared, "goalie_eb": values}
        counts += input_coverage(run, chosen, history["teams"], history["goalies"], starters)
    return runs["actual"], runs["guess"], counts


def _predictions(
    actual: Sequence[TrainingRow], guess: Sequence[TrainingRow], plan: RoundPlan
) -> dict[str, dict[int, float]]:
    seasons = seasons_between(actual, plan.scored)

    def run(features: Sequence[str], scored: Sequence[TrainingRow]) -> dict[int, float]:
        return walk_forward(actual, scored, features, seasons, plan.fit_first)

    probs = {name: run(features, actual) for name, features in ARMS.items()}
    probs["reference"] = run(REFERENCE, actual)
    probs["joint_guess"] = run(JOINT, guess)
    probs["reference_guess"] = run(REFERENCE, guess)
    probs["elo"] = {
        r.game.game_id: sigmoid(r.features.elo_logit)
        for r in actual
        if r.game.game_id in probs["reference"]
    }
    return probs


def _comparisons(
    probs: Mapping[str, Mapping[int, float]], rows: Sequence[TrainingRow], plan: RoundPlan
) -> list[dict]:
    pairs = [(name, "reference") for name in ARMS]
    pairs += [("joint_guess", "reference_guess"), ("reference", "elo"), ("joint", "elo")]
    found = []
    for window, seasons in plan.windows:
        for arm, base in pairs:
            result = compare(probs[arm], probs[base], rows, seasons)
            found.append({"window": window, "arm": arm, "against": base, **result})
    return found


def _spread(values: Mapping[str, Mapping[int, float]], ids: Sequence[int]) -> list[dict]:
    """Return the standard deviation of each new feature."""
    return [
        {"feature": name, "sd": pstdev([values[name][game_id] for game_id in ids])}
        for name in NEW_FEATURES
    ]


def _records(
    probs: Mapping[str, Mapping[int, float]], rows: Sequence[TrainingRow], plan: RoundPlan
) -> list[GameRecord]:
    seasons = seasons_between(rows, plan.scored)
    games = ordered_games(probs["reference"], rows, seasons)
    return [
        GameRecord(
            g.game.game_id,
            g.game.start,
            g.game.home,
            g.game.away,
            run,
            probs[run][g.game.game_id],
            g.home_won,
        )
        for run in ("elo", "reference", "joint", "joint_guess")
        for g in games
    ]


def run_round(
    conn: sqlite3.Connection,
    actual: Sequence[TrainingRow],
    guess: Sequence[TrainingRow],
    plan: RoundPlan,
) -> tuple[dict, list[GameRecord]]:
    """Tune on the tuning seasons, then score the reference, the joint arm, and ablations."""
    last = plan.scored[1]
    history = {"teams": load_team_games(conn, last), "goalies": load_goalie_games(conn, last)}
    check_inputs(actual, history["teams"], plan)
    tuning = _tune(actual, history, plan)
    in_range = [r for r in actual if plan.fit_first <= r.game.season <= last]
    games = [r.game for r in in_range]
    values, guess_values, counts = _values(conn, games, history, tuning, plan)
    with_actual = add_values(in_range, values)
    scored_guess = [r for r in guess if plan.scored[0] <= r.game.season <= plan.scored[1]]
    with_guess = add_values(scored_guess, guess_values)
    probs = _predictions(with_actual, with_guess, plan)
    primary = plan.windows[0][1]
    ids = [r.game.game_id for r in ordered_games(probs["reference"], with_actual, primary)]
    report = {
        "label": "exploratory",
        "last_season": plan.scored[1],
        "reference_features": list(REFERENCE),
        "joint_features": list(JOINT),
        "tuning": tuning,
        "comparisons": _comparisons(probs, with_actual, plan),
        "primary_window_features": _spread(values, ids),
        "input_coverage": counts,
        "goalie_row_gaps": goalie_row_gaps(conn, plan.fit_first, last),
    }
    return report, _records(probs, with_actual, plan)


def check_report(report: Mapping) -> None:
    validate_json(report, json.loads(SCHEMA.read_text(encoding="utf-8")), SCHEMA.name)


def _summary(report: Mapping) -> str:
    lines = ["window    arm              against          games  difference  interval"]
    for row in report["comparisons"]:
        interval = row["interval"]
        shown = "none" if interval is None else f"{interval[0]:+.4f} to {interval[1]:+.4f}"
        lines.append(
            f"{row['window']:<9} {row['arm']:<16} {row['against']:<16} {row['games']:>5}"
            f"  {row['difference']:+.5f}    {shown}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, plan: RoundPlan | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the exploratory joint test of #78.")
    parser.add_argument("--db", type=Path, required=True, help="the store, opened read only")
    parser.add_argument("--out-dir", type=Path, required=True, help="where to write the results")
    parser.add_argument("--workers", type=int, default=1, help="processes that build the rows")
    options = parser.parse_args(argv)
    plan = plan or RoundPlan()
    options.out_dir.mkdir(parents=True, exist_ok=True)
    conn = open_read_only(options.db)
    try:
        rows_plan = SeasonPlan(
            burn_in=min(plan.fit_first, SeasonPlan().burn_in),
            fit_first=plan.fit_first,
            scored=plan.scored,
        )
        actual, guess = build_sharded(conn, rows_plan, REFERENCE, options.workers)
        report, records = run_round(conn, actual, guess, plan)
    finally:
        conn.close()
    _write(options.out_dir, report, records)
    print(_summary(report))


def _write(out_dir: Path, report: dict, records: Sequence[GameRecord]) -> None:
    """Write both files, and keep the files of an earlier run when the report is not valid."""
    partial = out_dir / "games.csv.partial"
    write_game_records(partial, records)
    report["games_csv_sha256"] = hashlib.sha256(partial.read_bytes()).hexdigest()
    check_report(report)
    partial.replace(out_dir / "games.csv")
    text = json.dumps(report, indent=2) + "\n"
    (out_dir / "report.json").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
