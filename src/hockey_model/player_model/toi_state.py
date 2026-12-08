"""The pure math of the ice time forecast (#55).

A forecast is a weighted mean of the earlier games of a player, shrunk to the mean of the
position group. The live model and the evaluation both read these functions, so the two cannot
differ. The module makes no query. Design: docs/design/toi-forecast.md
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NamedTuple

from hockey_model.game_model.seasons import previous_season


class Series(StrEnum):
    """One series of ice time: the total, or the time in one strength state."""

    ALL = "all"
    EV = "ev"
    PP = "pp"
    SH = "sh"


STRENGTHS = (Series.EV, Series.PP, Series.SH)
# The league values come from this many seasons before the season of the cutoff.
TRAINING_SEASONS = 2
# A history also reads this many seasons before the training seasons, so that a player of a
# training season does not look new.
WARMUP_SEASONS = 1
# The first count of earlier games of each spread group.
BAND_FLOORS = (0, 1, 5, 20)
# A smaller group takes the spread of its whole position group.
MIN_BAND_RESIDUALS = 30


@dataclass(frozen=True, slots=True)
class Settings:
    """The half-life in games, and the prior weight in games, of one series."""

    half_life: float
    prior: float


# Chosen on the selection seasons only, by the next-game error of each series:
# scripts/research/toi_forecast.py and docs/design/toi-forecast.md.
SETTINGS: Mapping[Series, Settings] = {
    Series.ALL: Settings(half_life=3, prior=0.5),
    Series.EV: Settings(half_life=3, prior=0.5),
    Series.PP: Settings(half_life=3, prior=0),
    Series.SH: Settings(half_life=5, prior=0),
}


@dataclass(frozen=True, slots=True)
class SkaterGame:
    """One game of one dressed skater.

    ``split`` is the seconds in ``ev``, ``pp``, and ``sh``. It is None when the game has no
    usable stints, which is missing data and not zero time.
    """

    game_id: int
    season: int
    start: datetime
    team: str
    nhl_id: int
    group: str
    seconds: int
    split: tuple[int, int, int] | None = None

    def value(self, series: Series) -> int | None:
        """Return the seconds of ``series``, or None when the game does not hold them."""
        if series is Series.ALL:
            return self.seconds
        return None if self.split is None else self.split[STRENGTHS.index(series)]


class Decayed(NamedTuple):
    """The weighted sum of a series, its weight, and the count of games."""

    total: float
    weight: float
    games: int


EMPTY = Decayed(0.0, 0.0, 0)
History = Mapping[Series, Decayed]
NO_HISTORY: History = dict.fromkeys(Series, EMPTY)


def add(state: Decayed, value: float, half_life: float) -> Decayed:
    """Return ``state`` after one more game."""
    decay = 0.5 ** (1.0 / half_life)
    return Decayed(state.total * decay + value, state.weight * decay + 1.0, state.games + 1)


def shrink(state: Decayed, mean: float, prior: float) -> float:
    """Return the weighted mean of ``state``, with ``mean`` counted as ``prior`` games."""
    if not state.games:
        return mean
    return (state.total + prior * mean) / (state.weight + prior)


def band_of(games: int) -> int:
    """Return the spread group of a count of earlier games."""
    return sum(games >= floor for floor in BAND_FLOORS) - 1


def advance(history: History, game: SkaterGame, settings: Mapping[Series, Settings]) -> History:
    """Return ``history`` after ``game``. A series that the game does not hold does not move."""
    after = dict(history)
    for series in Series:
        value = game.value(series)
        if value is not None:
            after[series] = add(history[series], value, settings[series].half_life)
    return after


def to_total(states: Mapping[Series, float], total: float) -> dict[Series, float]:
    """Return the strength states scaled so that they sum to ``total``."""
    found = sum(states[series] for series in STRENGTHS)
    if not found:
        return {Series.EV: total, Series.PP: 0.0, Series.SH: 0.0}
    return {series: total * (states[series] / found) for series in STRENGTHS}


def predict(
    history: History,
    group: str,
    means: Mapping[tuple[Series, str], float],
    settings: Mapping[Series, Settings],
) -> dict[Series, float]:
    """Return the forecast seconds of each series that the league holds.

    The strength states sum to the total.
    """
    if (Series.ALL, group) not in means:
        raise ValueError(
            f"forecast ice time: the training seasons hold no game of the position group "
            f"{group!r}; refresh the earlier seasons"
        )
    found = {
        series: shrink(history[series], means[(series, group)], settings[series].prior)
        for series in Series
        if (series, group) in means
    }
    if len(found) == len(Series):
        found.update(to_total(found, found[Series.ALL]))
    return found


def history_means(
    games: Iterable[SkaterGame], group: str, league: League, settings: Mapping[Series, Settings]
) -> dict[Series, float]:
    """Return the forecast of a player whose earlier games are ``games``, oldest first."""
    history = NO_HISTORY
    for game in games:
        history = advance(history, game, settings)
    return predict(history, group, league.means, settings)


@dataclass(frozen=True, slots=True)
class League:
    """The values that a forecast reads from the training seasons.

    ``targets`` is the mean summed skater seconds of a team game. ``spreads`` is keyed by
    series, position group, and band, and the band None holds the whole position group.
    ``seasons`` names the training seasons that held a game.
    """

    means: Mapping[tuple[Series, str], float]
    targets: Mapping[Series, float]
    spreads: Mapping[tuple[Series, str, int | None], float]
    seasons: tuple[int, ...]

    def spread(self, series: Series, group: str, games: int) -> float:
        """Return the spread of a forecast of a player with ``games`` earlier games."""
        found = self.spreads.get((series, group, band_of(games)))
        if found is None:
            found = self.spreads.get((series, group, None))
        if found is None:
            raise ValueError(
                f"forecast ice time: no residual of series {series.value!r} for the position "
                f"group {group!r}; refresh the earlier seasons"
            )
        return found


def training_seasons(season: int) -> tuple[int, ...]:
    """Return the training seasons of a cutoff in ``season``, oldest first."""
    found = [season]
    for _ in range(TRAINING_SEASONS):
        found.append(previous_season(found[-1]))
    return tuple(reversed(found[1:]))


def history_start(season: int) -> int:
    """Return the first season that a forecast in ``season`` reads."""
    first = training_seasons(season)[0]
    for _ in range(WARMUP_SEASONS):
        first = previous_season(first)
    return first


def _mean_of[K](values: Mapping[K, Sequence[float]]) -> dict[K, float]:
    return {key: math.fsum(found) / len(found) for key, found in values.items()}


def position_means(games: Sequence[SkaterGame]) -> dict[tuple[Series, str], float]:
    """Return the mean seconds of each series and position group over the games that hold it."""
    values: dict[tuple[Series, str], list[float]] = defaultdict(list)
    for game in games:
        for series in Series:
            value = game.value(series)
            if value is not None:
                values[(series, game.group)].append(value)
    return _mean_of(values)


def _targets(games: Sequence[SkaterGame]) -> dict[Series, float]:
    sums: dict[Series, dict[tuple[int, str], float]] = {s: defaultdict(float) for s in Series}
    for game in games:
        for series in Series:
            value = game.value(series)
            if value is not None:
                sums[series][(game.game_id, game.team)] += value
    targets = {
        series: math.fsum(found.values()) / len(found) for series, found in sums.items() if found
    }
    if Series.EV in targets:
        # The stints are often unusable for an overtime game (#403), so the games with a split
        # run short. Even strength takes the rest of the time of every game.
        special = targets[Series.PP] + targets[Series.SH]
        targets[Series.EV] = max(targets[Series.ALL] - special, 0.0)
    return targets


def spreads_of(squares: Mapping[tuple[Series, str, int], Sequence[float]]) -> dict:
    """Return the root mean square of each group of squared residuals.

    A group is keyed by series, position group, and band. A band with too few residuals
    is left out, and the key with the band None holds the whole position group.
    """
    whole: dict[tuple[Series, str, None], list[float]] = defaultdict(list)
    for (series, group, _), found in squares.items():
        whole[(series, group, None)].extend(found)
    large = {key: found for key, found in squares.items() if len(found) >= MIN_BAND_RESIDUALS}
    return {key: math.sqrt(value) for key, value in _mean_of({**whole, **large}).items()}


def fit_league(
    games: Iterable[SkaterGame], season: int, settings: Mapping[Series, Settings]
) -> League:
    """Return the league values of a forecast whose cutoff is in ``season``.

    ``games`` can hold any season. The function reads the training seasons and the warm-up
    season before them.
    """
    seasons, first = training_seasons(season), history_start(season)
    read = sorted(
        (g for g in games if first <= g.season < season), key=lambda g: (g.start, g.game_id)
    )
    training = [g for g in read if g.season in seasons]
    if not training:
        raise ValueError(
            f"fit the ice time league values: no skater game in the seasons "
            f"{' and '.join(map(str, seasons))}; refresh those seasons"
        )
    means = position_means(training)
    histories: dict[int, History] = defaultdict(lambda: NO_HISTORY)
    squares: dict[tuple[Series, str, int], list[float]] = defaultdict(list)
    for game in read:
        history = histories[game.nhl_id]
        if game.season in seasons:
            for series, forecast in predict(history, game.group, means, settings).items():
                value = game.value(series)
                if value is not None:
                    band = band_of(history[series].games)
                    squares[(series, game.group, band)].append((value - forecast) ** 2)
        histories[game.nhl_id] = advance(history, game, settings)
    read_seasons = tuple(sorted({g.season for g in training}))
    return League(means, _targets(training), spreads_of(squares), read_seasons)


def _scaled(values: Sequence[float], target: float) -> list[float]:
    total = math.fsum(values)
    if not total:
        return [target / len(values)] * len(values)
    return [target * (value / total) for value in values]


def scale_team(
    roster: Sequence[Mapping[Series, float]], targets: Mapping[Series, float]
) -> list[dict[Series, float]]:
    """Return the forecasts of one team scaled so that they sum to the team targets.

    With strength targets, each state is scaled on its own and the total is their sum.
    """
    scaled = [dict(player) for player in roster]
    states = [series for series in STRENGTHS if series in targets]
    for series in states or [Series.ALL]:
        column = _scaled([player[series] for player in roster], targets[series])
        for player, value in zip(scaled, column, strict=True):
            player[series] = value
    if states:
        for player in scaled:
            player[Series.ALL] = math.fsum(player[series] for series in states)
    return scaled
