"""The scores of the strength evaluation: goal forecasts and win probabilities (#41).

Every difference is paired by game, and its interval is the 95% block bootstrap. The result is
exploratory: earlier work inspected every scored season.
The pre-registration is in docs/design/strength-rates.md.
"""

import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from statistics import fmean
from typing import Any

from hockey_model.backtest.metrics import block_bootstrap_mean_ci, per_game_log_loss
from hockey_model.backtest.strength_eval import (
    AGGREGATE_GRID,
    STRENGTH_GRID,
    Forecaster,
    GoalGame,
    Plan,
    check_split_data,
    game_log_score,
    goal_games,
    in_range,
    select_settings,
)
from hockey_model.game_model.features import GoalieMode
from hockey_model.game_model.logistic import fit_logistic, predict_logistic
from hockey_model.game_model.nhl_model import goal_projection
from hockey_model.game_model.strength_classes import StrengthClass
from hockey_model.game_model.strength_rates import (
    NO_LEAGUE,
    Settings,
    StrengthForecast,
    log_ratio,
)
from hockey_model.game_model.training import TrainingRow, training_rows
from hockey_model.store.strength_balance import balance_summary, game_balances
from hockey_model.store.strength_reads import StrengthRead, strength_games

TAIL = 0.025
LEVEL = 0.8
V1, AGGREGATE, STRENGTH = "v1", "aggregate", "strength"
REFERENCE = ("xg_form", "rest")
CANDIDATES = (
    ("strength_xg", "rest"),
    ("xg_form", "strength_xg", "rest"),
    ("aggregate_xg", "rest"),
)

Forecasts = Mapping[str, Sequence[StrengthForecast]]


def paired(candidate: Sequence[float], baseline: Sequence[float]) -> dict[str, Any]:
    """Return the mean paired difference of two losses, and its interval."""
    differences = [c - b for c, b in zip(candidate, baseline, strict=True)]
    low, high = block_bootstrap_mean_ci(differences, TAIL)
    return {"mean_difference": fmean(differences), "interval": [low, high]}


def _losses(games: Sequence[GoalGame], found: Sequence[StrengthForecast]) -> list[float]:
    return [game_log_score(f, g.observed) for f, g in zip(found, games, strict=True)]


def _goal_summary(games: Sequence[GoalGame], found: Sequence[StrengthForecast]) -> dict:
    """Return the score, the mean forecast, and the interval coverage of one estimator."""
    sides = []
    for game, forecast in zip(games, found, strict=True):
        for mean, observed in zip(
            (forecast.home_goals, forecast.away_goals), game.observed, strict=True
        ):
            interval = goal_projection(mean, LEVEL, f"score game {game.game.game_id}")
            sides.append((mean, observed, interval.low, interval.high))
    return {
        "log_score": fmean(_losses(games, found)),
        "mean_forecast": fmean([s[0] for s in sides]),
        "mean_observed": fmean([s[1] for s in sides]),
        "coverage": fmean([float(low <= seen <= high) for _, seen, low, high in sides]),
        "width": fmean([high - low for *_, low, high in sides]),
    }


def goal_scores(
    games: Sequence[GoalGame], forecasts: Forecasts, seasons: tuple[int, int]
) -> dict[str, Any]:
    """Return the goal scores of each estimator on the games of ``seasons``."""
    keep = [i for i, g in enumerate(games) if in_range(g.game.season, seasons)]
    chosen = [games[i] for i in keep]
    picked = {name: [found[i] for i in keep] for name, found in forecasts.items()}
    losses = {name: _losses(chosen, found) for name, found in picked.items()}
    return {
        "games": len(chosen),
        "estimators": {name: _goal_summary(chosen, found) for name, found in picked.items()},
        "strength_minus_v1": paired(losses[STRENGTH], losses[V1]),
        "strength_minus_aggregate": paired(losses[STRENGTH], losses[AGGREGATE]),
        "aggregate_minus_v1": paired(losses[AGGREGATE], losses[V1]),
    }


def _with_features(rows: Sequence[TrainingRow], forecasts: Mapping[int, tuple]) -> list:
    found = []
    for row in rows:
        strength, aggregate = forecasts[row.game.game_id]
        values = {**row.features.values, "strength_xg": strength, "aggregate_xg": aggregate}
        found.append(replace(row, features=replace(row.features, values=values)))
    return found


def _walk_forward(
    rows: Sequence[TrainingRow], features: Sequence[str], seasons: Sequence[int]
) -> list[tuple[int, float, bool]]:
    """Return the season, the home win chance, and the result of each scored row."""
    found = []
    for season in seasons:
        train = [r for r in rows if r.game.season < season]
        test = [r for r in rows if r.game.season == season]
        fit = fit_logistic([r.features for r in train], [r.home_won for r in train], features)
        found.extend((season, predict_logistic(fit, r.features), r.home_won) for r in test)
    return found


def win_scores(rows: Sequence[TrainingRow], plan: Plan) -> dict[str, Any]:
    """Return the paired log loss of each candidate against the reference features."""
    # The first fit season has no earlier row to fit from, so it is never scored.
    seasons = sorted(
        {
            r.game.season
            for r in rows
            if in_range(r.game.season, plan.score) and r.game.season > plan.fit_first
        }
    )
    runs = {names: _walk_forward(rows, names, seasons) for names in (REFERENCE, *CANDIDATES)}
    found: dict[str, Any] = {}
    for label, window in (("all", plan.score), ("primary", plan.primary)):
        losses = {}
        for names, run in runs.items():
            kept = [(p, won) for season, p, won in run if in_range(season, window)]
            losses[names] = per_game_log_loss([p for p, _ in kept], [w for _, w in kept])
        found[label] = {
            "games": len(losses[REFERENCE]),
            "reference_log_loss": fmean(losses[REFERENCE]),
            "candidates": {
                ",".join(names): {
                    "log_loss": fmean(losses[names]),
                    **paired(losses[names], losses[REFERENCE]),
                }
                for names in CANDIDATES
            },
        }
    return found


def _settings(settings: Settings, score: float) -> dict[str, Any]:
    return {**asdict(settings), "selection_log_score": score}


def _other_share(read: StrengthRead, season: int) -> float | None:
    """Return the share of team seconds in the ``other`` class, which a broken read inflates."""
    totals = [t for g in read.games if g.season == season for t in (g.home_totals, g.away_totals)]
    seconds = sum(sum(t.seconds.values()) for t in totals)
    other = sum(t.seconds.get(StrengthClass.OTHER, 0) for t in totals)
    return other / seconds if seconds else None


def coverage(
    read: StrengthRead,
    games: Sequence[GoalGame],
    forecasts: Sequence[StrengthForecast],
    rows: Sequence[TrainingRow],
) -> dict[str, dict[str, Any]]:
    """Return what each season used, replaced, and left out. History seasons are listed too."""
    scored = Counter(g.game.season for g in games)
    fallback: Counter[int] = Counter()
    no_league: Counter[int] = Counter()
    for game, forecast in zip(games, forecasts, strict=True):
        fallback[game.game.season] += forecast.fallback is not None
        no_league[game.game.season] += forecast.fallback == NO_LEAGUE
    substituted = Counter(g.game.season for g in games if g.v1_substituted)
    imputed = Counter(r.game.season for r in rows if r.features.imputed)
    usable = Counter(g.season for g in read.games)
    seasons = set(scored) | set(usable) | {season for season, _ in read.excluded}
    return {
        str(season): {
            "scored_games": scored[season],
            "fallback_games": fallback[season],
            "fallback_no_league": no_league[season],
            "v1_substituted": substituted[season],
            "reference_imputed": imputed[season],
            "strength_games": usable[season],
            "other_share": _other_share(read, season),
            "excluded": {r: n for (s, r), n in sorted(read.excluded.items()) if s == season},
        }
        for season in sorted(seasons)
    }


def _check_seasons(games: Sequence[GoalGame], plan: Plan) -> None:
    """Raise when a season of the primary reading has no game, because its label would lie."""
    found = {g.game.season for g in games}
    first, last = plan.primary
    missing = [s for s in range(first, last + 1, 10_001) if s not in found]
    if missing:
        raise ValueError(
            f"evaluate strength rates: the store holds no final game of season "
            f"{', '.join(map(str, missing))}; refresh those seasons, then run again"
        )


def score_strength(conn: sqlite3.Connection, read: StrengthRead, plan: Plan) -> dict[str, Any]:
    """Return the evaluation numbers of the strength totals in ``read``."""
    games = goal_games(conn, plan.fit_first, plan.score[1])
    _check_seasons(games, plan)
    selection = [g for g in games if in_range(g.game.season, plan.select)]
    chosen, forecasts = {}, {V1: [g.v1 for g in games]}
    for name, one_class, grid in (
        (STRENGTH, False, STRENGTH_GRID),
        (AGGREGATE, True, AGGREGATE_GRID),
    ):
        forecaster = Forecaster(read.games, one_class=one_class)
        settings, score = select_settings(forecaster, selection, grid)
        chosen[name] = _settings(settings, score)
        forecasts[name] = forecaster.forecasts(games, settings)
    primary = [
        f
        for g, f in zip(games, forecasts[STRENGTH], strict=True)
        if in_range(g.game.season, plan.primary)
    ]
    check_split_data(primary, "primary reading")
    ratios = {
        g.game.game_id: (log_ratio(s), log_ratio(a))
        for g, s, a in zip(games, forecasts[STRENGTH], forecasts[AGGREGATE], strict=True)
    }
    rows = training_rows(conn, plan.fit_first, plan.score[1], GoalieMode.ACTUAL, names=REFERENCE)
    return {
        "settings": chosen,
        "coverage": coverage(read, games, forecasts[STRENGTH], rows),
        "faults": [list(fault) for fault in read.faults],
        "balance": balance_summary(game_balances(conn), plan.score[1]),
        "goals": {
            "all": goal_scores(games, forecasts, plan.score),
            "primary": goal_scores(games, forecasts, plan.primary),
        },
        "wins": win_scores(_with_features(rows, ratios), plan),
    }


def evaluate_strength(conn: sqlite3.Connection, plan: Plan | None = None) -> dict[str, Any]:
    """Run the whole evaluation on the store and return its numbers. Nothing is written."""
    return score_strength(conn, strength_games(conn), Plan() if plan is None else plan)
