"""Choose the half-life and the prior of each series of the ice time forecast (#55).

The choice reads the selection seasons only, by the next-game mean absolute error. The grid and
the rule are the pre-registration in docs/design/toi-forecast.md.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product

from hockey_model.game_model.seasons import SELECT_TRAIN
from hockey_model.player_model.toi_state import (
    EMPTY,
    Series,
    Settings,
    SkaterGame,
    add,
    position_means,
    shrink,
    training_seasons,
)

HALF_LIVES = (1, 2, 3, 5, 8, 13, 21)
PRIORS = (0, 0.5, 1, 2, 4, 8)
GRID = tuple(Settings(half_life, prior) for half_life, prior in product(HALF_LIVES, PRIORS))


@dataclass(frozen=True, slots=True)
class Choice:
    """The chosen settings of one series, their error in seconds, and the scored games."""

    settings: Settings
    mae: float
    games: int


Means = Mapping[int, Mapping[tuple[Series, str], float]]


def _means_by_season(games: Sequence[SkaterGame], seasons: Sequence[int]) -> Means:
    """Return, for each scored season, the position means of the seasons before it."""
    found = {}
    for season in seasons:
        earlier = [g for g in games if g.season in training_seasons(season)]
        held = {g.season for g in earlier}
        missing = [before for before in training_seasons(season) if before not in held]
        if missing:
            raise ValueError(
                f"select ice time settings: no skater game in season {missing[0]}, which is "
                f"one of the training seasons of {season}; refresh season {missing[0]}"
            )
        found[season] = position_means(earlier)
    return found


def _series_errors(
    games: Iterable[SkaterGame], series: Series, means: Means
) -> tuple[list[float], int]:
    """Return the summed absolute error of each grid point, and the count of scored games."""
    # The state of a player depends on the half-life only, so each prior reads the same states.
    states: dict[int, list] = defaultdict(lambda: [EMPTY] * len(HALF_LIVES))
    errors = [0.0] * len(GRID)
    scored = 0
    for game in games:
        value = game.value(series)
        if value is None:
            continue
        held = states[game.nhl_id]
        mean = means.get(game.season, {}).get((series, game.group))
        if mean is not None:
            scored += 1
            for index, (state, prior) in enumerate(product(held, PRIORS)):
                errors[index] += abs(value - shrink(state, mean, prior))
        states[game.nhl_id] = [
            add(state, value, half_life) for state, half_life in zip(held, HALF_LIVES, strict=True)
        ]
    return errors, scored


def selection_seasons(
    games: Iterable[SkaterGame], seasons: tuple[int, int] = SELECT_TRAIN
) -> tuple[int, int]:
    """Return the range of scored seasons, from the first that two training seasons precede.

    The first seasons of a store have no earlier game to give the two training seasons that
    the model names, so the selection starts at the first season that has them.
    """
    held = {g.season for g in games}
    starts = [
        season
        for season in sorted(held)
        if seasons[0] <= season <= seasons[1]
        and all(before in held for before in training_seasons(season))
    ]
    if not starts:
        raise ValueError(
            f"select ice time settings: no season of {seasons[0]} to {seasons[1]} has the "
            f"two training seasons before it; refresh the seasons before those"
        )
    return starts[0], seasons[1]


def select_settings(
    games: Iterable[SkaterGame], seasons: tuple[int, int] = SELECT_TRAIN
) -> dict[Series, Choice]:
    """Return the choice of each series that the selection seasons hold.

    A tie keeps the first point of the grid, which has the shortest half-life and the
    smallest prior.
    """
    read = sorted((g for g in games if g.season <= seasons[1]), key=lambda g: (g.start, g.game_id))
    scored_seasons = sorted({g.season for g in read if g.season >= seasons[0]})
    means = _means_by_season(read, scored_seasons)
    found = {}
    for series in Series:
        errors, scored = _series_errors(read, series, means)
        if scored:
            best = min(range(len(GRID)), key=lambda index: errors[index])
            found[series] = Choice(GRID[best], errors[best] / scored, scored)
    return found
