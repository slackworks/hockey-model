"""Walk-forward scoring and paired comparison for the #78 joint test."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from hockey_model.backtest.metrics import (
    block_bootstrap_mean_ci,
    bootstrap_problem,
    per_game_log_loss,
)
from hockey_model.game_model.logistic import fit_logistic, predict_logistic
from hockey_model.game_model.seasons import INTERVAL_TAIL, REGULAR_SEASON_TYPE
from hockey_model.game_model.training import TrainingRow


def add_values(
    rows: Sequence[TrainingRow], extra: Mapping[str, Mapping[int, float]]
) -> list[TrainingRow]:
    """Return ``rows`` with one more feature value for each name in ``extra``."""
    added = []
    for row in rows:
        new = {name: values[row.game.game_id] for name, values in extra.items()}
        features = replace(row.features, values={**row.features.values, **new})
        added.append(replace(row, features=features))
    return added


def walk_forward(
    fit_rows: Sequence[TrainingRow],
    score_rows: Sequence[TrainingRow],
    features: Sequence[str],
    seasons: Sequence[int],
    fit_first: int,
) -> dict[int, float]:
    """Return the home win chance of each regular season game of ``seasons``.

    Each season is scored by a fit on the seasons before it.
    """
    probs: dict[int, float] = {}
    for season in seasons:
        earlier = [r for r in fit_rows if fit_first <= r.game.season < season]
        if not earlier:
            raise ValueError(
                f"walk forward: no games to fit before season {season}; pick a later season"
            )
        fit = fit_logistic([r.features for r in earlier], [r.home_won for r in earlier], features)
        for row in score_rows:
            if row.game.season == season and row.game.game_type == REGULAR_SEASON_TYPE:
                probs[row.game.game_id] = predict_logistic(fit, row.features)
    return probs


def ordered_games(
    probs: Mapping[int, float], rows: Sequence[TrainingRow], seasons: Sequence[int]
) -> list[TrainingRow]:
    """Return the scored rows of ``seasons`` in the order the block bootstrap needs."""
    chosen = [r for r in rows if r.game.season in seasons and r.game.game_id in probs]
    return sorted(chosen, key=lambda r: (r.game.season, r.game.start, r.game.game_id))


def compare(
    probs: Mapping[int, float],
    reference: Mapping[int, float],
    rows: Sequence[TrainingRow],
    seasons: Sequence[int],
) -> dict:
    """Return the paired log loss of ``probs`` against ``reference`` on the same games.

    The interval is the 5th to 95th percentile of the block bootstrap, or ``None`` when
    the games are too few.
    """
    games = ordered_games(reference, rows, seasons)
    if not games:
        raise ValueError(f"compare: no scored games in seasons {list(seasons)}")
    wins = [g.home_won for g in games]
    mine = per_game_log_loss([probs[g.game.game_id] for g in games], wins)
    base = per_game_log_loss([reference[g.game.game_id] for g in games], wins)
    diffs = [a - b for a, b in zip(mine, base, strict=True)]
    interval = None
    if bootstrap_problem(len(diffs)) is None:
        interval = list(block_bootstrap_mean_ci(diffs, INTERVAL_TAIL))
    return {
        "games": len(games),
        "log_loss": sum(mine) / len(games),
        "reference_log_loss": sum(base) / len(games),
        "difference": sum(diffs) / len(games),
        "interval": interval,
    }
