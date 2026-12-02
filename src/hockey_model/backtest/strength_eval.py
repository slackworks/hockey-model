"""Walk-forward goal forecasts of the strength rates against the aggregate forms (#41).

The settings are chosen on the selection seasons only. Each season is scored with league values
from earlier seasons, and each forecast reads games that were over at the game start.
The pre-registration is in docs/design/strength-rates.md.
"""

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product

from hockey_model.game import MissingKind
from hockey_model.game_model.nhl_model import aggregate_goal_rates
from hockey_model.game_model.seasons import EXPLORATION, FIT_FIRST, SELECT_TRAIN
from hockey_model.game_model.strength_rates import (
    MIN_GOALS,
    League,
    Settings,
    StrengthForecast,
    StrengthGame,
    StrengthHistory,
    StrengthModel,
    collapse,
    league_baseline,
    strength_forecast,
)
from hockey_model.reconcile import goals_in_play
from hockey_model.sources.nhl import GameRow
from hockey_model.store.reads import LATEST_GAME, final_games_before

# One game of each class in seconds, so that a prior weight reads as a count of games.
EV_GAME_SECONDS = 2900
ST_GAME_SECONDS = 300
ALL_GAME_SECONDS = 3600
WINDOWS = (20, 41, 82)
EV_PRIOR_GAMES = (5, 10, 20, 40, 80)
ST_PRIOR_GAMES = (10, 20, 40, 80, 160)
ALL_PRIOR_GAMES = (5, 10, 20, 40, 80)
# A larger share of fallback forecasts means that the split data are broken or absent,
# so a score would compare v1 with itself.
MAX_FALLBACK_SHARE = 0.25

STRENGTH_GRID = tuple(
    Settings(w, ev * EV_GAME_SECONDS, st * ST_GAME_SECONDS)
    for w, ev, st in product(WINDOWS, EV_PRIOR_GAMES, ST_PRIOR_GAMES)
)
# The aggregate control holds all play in one class, so it has no special-teams prior.
AGGREGATE_GRID = tuple(
    Settings(w, k * ALL_GAME_SECONDS, 0.0) for w, k in product(WINDOWS, ALL_PRIOR_GAMES)
)


@dataclass(frozen=True, slots=True)
class Plan:
    """The season ranges of an evaluation, each with both ends included."""

    select: tuple[int, int] = SELECT_TRAIN
    score: tuple[int, int] = EXPLORATION
    primary: tuple[int, int] = (20222023, 20252026)
    fit_first: int = FIT_FIRST


@dataclass(frozen=True, slots=True)
class GoalGame:
    """A scored game: the goals in play of each side, and the v1 forecast.

    ``v1_substituted`` says that v1 used actual goals or a constant, not MoneyPuck values.
    """

    game: GameRow
    observed: tuple[int, int]
    v1: StrengthForecast
    v1_substituted: bool = False


def count_log_score(mean: float, observed: int) -> float:
    """Return minus the log of the Poisson chance of ``observed``. Lower is better."""
    rate = max(mean, MIN_GOALS)
    return rate - observed * math.log(rate) + math.lgamma(observed + 1)


def game_log_score(forecast: StrengthForecast, observed: tuple[int, int]) -> float:
    """Return the log score of a game: the home side plus the away side."""
    return count_log_score(forecast.home_goals, observed[0]) + count_log_score(
        forecast.away_goals, observed[1]
    )


def in_range(season: int, seasons: tuple[int, int]) -> bool:
    """Return whether ``season`` is inside the range, ends included."""
    return seasons[0] <= season <= seasons[1]


def goal_games(conn: sqlite3.Connection, first: int, last: int) -> list[GoalGame]:
    """Return the final games of the seasons from ``first`` through ``last``, oldest first."""
    found = []
    for game in final_games_before(conn, LATEST_GAME):
        if not in_range(game.season, (first, last)):
            continue
        goals = goals_in_play(
            game.home, game.away, (game.home_score, game.away_score), game.last_period
        )
        if isinstance(goals, str):
            raise ValueError(f"score game {game.game_id}: {goals}; refresh the game again")
        home, away, notes, _ = aggregate_goal_rates(conn, game.home, game.away, game.start)
        found.append(
            GoalGame(
                game,
                (goals[game.home], goals[game.away]),
                StrengthForecast(home, away),
                any(note.kind is MissingKind.XG_FORM for note in notes),
            )
        )
    return found


class Forecaster:
    """The walk-forward forecasts of one estimator, with the history built one time."""

    def __init__(self, strength: Sequence[StrengthGame], *, one_class: bool = False) -> None:
        games = [collapse(g) for g in strength] if one_class else list(strength)
        self._history = StrengthHistory(games)
        self._games = games
        self._leagues: dict[int, League | None] = {}

    def _model(self, season: int, settings: Settings) -> StrengthModel:
        if season not in self._leagues:
            self._leagues[season] = league_baseline(g for g in self._games if g.season < season)
        return StrengthModel(self._history, self._leagues[season], settings)

    def forecasts(self, games: Sequence[GoalGame], settings: Settings) -> list[StrengthForecast]:
        """Return the forecast of each game, with the v1 rates where the split data are missing."""
        return [
            strength_forecast(
                self._model(g.game.season, settings),
                (g.game.home, g.game.away),
                g.game.start,
                lambda v1=g.v1: (v1.home_goals, v1.away_goals),
            )
            for g in games
        ]


def check_split_data(forecasts: Sequence[StrengthForecast], label: str) -> None:
    """Raise when too many ``forecasts`` are the v1 fallback for a comparison to mean anything."""
    reasons = [f.fallback for f in forecasts if f.fallback is not None]
    if len(reasons) > MAX_FALLBACK_SHARE * len(forecasts):
        raise ValueError(
            f"evaluate strength rates: {len(reasons)} of {len(forecasts)} games of the {label} "
            f"took the v1 fallback ({reasons[0]}); run the event backfill and store reconcile, "
            "then run again"
        )


def select_settings(
    forecaster: Forecaster, games: Sequence[GoalGame], grid: Sequence[Settings]
) -> tuple[Settings, float]:
    """Return the settings with the lowest mean log score on ``games``, and that score."""
    if not games:
        raise ValueError("select strength settings: no game in the selection seasons")
    scored = []
    for settings in grid:
        found = forecaster.forecasts(games, settings)
        total = sum(game_log_score(f, g.observed) for f, g in zip(found, games, strict=True))
        scored.append((total / len(games), grid.index(settings)))
    score, index = min(scored)
    check_split_data(forecaster.forecasts(games, grid[index]), "selection seasons")
    return grid[index], score
