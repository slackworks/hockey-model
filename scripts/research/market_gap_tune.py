"""Choose the three estimator settings of the #78 joint test on the tuning seasons only."""

from collections.abc import Sequence
from dataclasses import dataclass

from market_gap_data import (
    GoalieGame,
    TeamGame,
    goalie_seasons,
    next_season_nll,
    rating_values,
    xg_decay_values,
)
from market_gap_features import GoaliePrior, fit_goalie_prior, goal_log_score
from market_gap_score import add_values, ordered_games, walk_forward

from hockey_model.backtest.metrics import log_loss
from hockey_model.game_model.training import TrainingRow


@dataclass(frozen=True, slots=True)
class RoundPlan:
    """The seasons and the finite grids of the round, fixed before any run."""

    fit_first: int = 20152016
    tune: tuple[int, int] = (20162017, 20212022)
    scored: tuple[int, int] = (20222023, 20252026)
    windows: tuple[tuple[str, tuple[int, ...]], ...] = (
        ("2025-26", (20252026,)),
        ("2024-25", (20242025,)),
        ("2024-26", (20242025, 20252026)),
        ("2022-26", (20222023, 20232024, 20242025, 20252026)),
    )
    decay_half_lives: tuple[float, ...] = (5.0, 10.0, 20.0, 40.0, 80.0)
    decay_priors: tuple[float, ...] = (0.0, 10.0, 30.0, 60.0)
    ridges: tuple[float, ...] = (1.0, 4.0, 16.0)
    rating_half_lives: tuple[float, ...] = (60.0, 120.0, 240.0)
    goalie_half_lives: tuple[float | None, ...] = (None, 365.0, 730.0)


def seasons_between(rows: Sequence[TrainingRow], bounds: tuple[int, int]) -> list[int]:
    """Return the seasons of ``rows`` from the first through the last of ``bounds``."""
    return sorted({r.game.season for r in rows if bounds[0] <= r.game.season <= bounds[1]})


def tune_recency(rows: Sequence[TrainingRow], history: Sequence[TeamGame], plan: RoundPlan) -> dict:
    """Pick the half-life and prior by walk-forward log loss on the tuning seasons."""
    wanted = [r for r in rows if r.game.season <= plan.tune[1]]
    seasons = seasons_between(wanted, plan.tune)
    games = [r.game for r in wanted]
    grid = []
    for half_life in plan.decay_half_lives:
        for prior in plan.decay_priors:
            values = xg_decay_values(games, history, half_life, prior)
            added = add_values(wanted, {"xg_decay": values})
            probs = walk_forward(added, added, ("xg_decay", "rest"), seasons, plan.fit_first)
            games_scored = ordered_games(probs, added, seasons)
            loss = log_loss(
                [probs[g.game.game_id] for g in games_scored], [g.home_won for g in games_scored]
            )
            grid.append({"half_life_games": half_life, "prior_xg": prior, "score": loss})
    best = min(grid, key=lambda g: g["score"])
    return {**best, "grid": grid}


def tune_ratings(rows: Sequence[TrainingRow], history: Sequence[TeamGame], plan: RoundPlan) -> dict:
    """Pick the ridge and half-life by the Poisson log score of goals on the tuning seasons."""
    games = [r.game for r in rows if plan.tune[0] <= r.game.season <= plan.tune[1]]
    goals = {(t.game_id, t.home): t.goals_for for t in history}
    known = [g for g in games if (g.game_id, True) in goals and (g.game_id, False) in goals]
    grid = []
    for ridge in plan.ridges:
        for half_life in plan.rating_half_lives:
            fitted = rating_values(known, history, ridge=ridge, half_life_days=half_life)
            means, seen = [], []
            for game in known:
                rating = fitted[game.game_id]
                means += [rating.home_mean, rating.away_mean]
                seen += [goals[(game.game_id, True)], goals[(game.game_id, False)]]
            grid.append(
                {"ridge": ridge, "half_life_days": half_life, "score": goal_log_score(means, seen)}
            )
    best = min(grid, key=lambda g: g["score"])
    return {**best, "grid": grid}


def tune_goalie(history: Sequence[GoalieGame], plan: RoundPlan) -> dict:
    """Fit the prior on the tuning seasons, then pick the half-life by next-season fit."""
    prior: GoaliePrior = fit_goalie_prior(goalie_seasons(history, *plan.tune))
    grid = [
        {"half_life_days": h, "score": next_season_nll(history, prior, h, plan.tune)}
        for h in plan.goalie_half_lives
    ]
    best = min(grid, key=lambda g: g["score"])
    return {
        **best,
        "new_mean": prior.new_mean,
        "known_mean": prior.known_mean,
        "strength": prior.strength,
        "grid": grid,
    }
