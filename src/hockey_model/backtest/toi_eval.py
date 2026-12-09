"""Walk-forward scores of the ice time forecast against its two baselines (#55).

Each season is scored with the league values that the live model would hold at its start, and
each forecast reads earlier games only. The estimators, the slices, and the verdict rule are
the pre-registration in docs/design/toi-forecast.md.
"""

import math
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from statistics import NormalDist, fmean
from typing import Any

from hockey_model.backtest.metrics import block_bootstrap_mean_ci, bootstrap_problem
from hockey_model.game_model.seasons import EXPLORATION
from hockey_model.player_model.toi_state import (
    NO_HISTORY,
    SETTINGS,
    History,
    League,
    Series,
    SkaterGame,
    advance,
    band_of,
    fit_league,
    history_start,
    predict,
    scale_team,
    spreads_of,
    training_seasons,
)
from hockey_model.sources.teams import franchise

MODEL, SCALED = "model", "scaled"
BASELINES = ("last_game", "last_10")
ESTIMATORS = (MODEL, *BASELINES)
SLICES = ("all", "F", "D", "role_change", "sparse", "traded")
# A scale of less than one second would make one exact value decide a log score.
SD_FLOOR = 1.0
INTERVAL_SHARE = 0.8
# Each end of the 95% interval cuts this share of the resampled means.
TAIL = 0.025
RECENT_GAMES = 10
ROLE_GAMES = 5
ROLE_CHANGE_SECONDS = 180
# The skaters that a team dresses, and the range that the live roster call accepts.
MIN_ROSTER = 15
MAX_ROSTER = 19


@dataclass(frozen=True, slots=True)
class Plan:
    """The scored seasons and the primary seasons, each with both ends included."""

    score: tuple[int, int] = EXPLORATION
    primary: tuple[int, int] = (20222023, 20252026)


DEFAULT_PLAN = Plan()


def normal_log_score(observed: float, mean: float, sd: float) -> float:
    """Return minus the log density of a normal truncated at 0. Lower is better."""
    scale = max(sd, SD_FLOOR)
    z = (observed - mean) / scale
    above_zero = 1.0 - NormalDist(mean, scale).cdf(0.0)
    return 0.5 * z * z + math.log(scale * math.sqrt(2 * math.pi)) + math.log(above_zero)


def central_interval(mean: float, sd: float) -> tuple[float, float]:
    """Return the central ``INTERVAL_SHARE`` interval of a normal truncated at 0."""
    normal = NormalDist(mean, max(sd, SD_FLOOR))
    below = normal.cdf(0.0)
    tail = (1.0 - INTERVAL_SHARE) / 2
    low, high = (normal.inv_cdf(below + q * (1.0 - below)) for q in (tail, 1.0 - tail))
    return low, high


def slices_of(
    seconds: Sequence[int], games: int, teams: Sequence[str], team: str
) -> tuple[str, ...]:
    """Return the slices of a game, from the earlier games of the player.

    ``seconds`` is the recent total times, oldest first, ``games`` the count of earlier games,
    and ``teams`` the franchises of the newest games.
    """
    found = []
    if len(seconds) >= RECENT_GAMES:
        before = seconds[:-ROLE_GAMES][-RECENT_GAMES:]
        if abs(fmean(seconds[-ROLE_GAMES:]) - fmean(before)) >= ROLE_CHANGE_SECONDS:
            found.append("role_change")
    if games < RECENT_GAMES:
        found.append("sparse")
    if any(other != franchise(team) for other in teams):
        found.append("traded")
    return tuple(found)


@dataclass(slots=True)
class _Player:
    """What the estimators and the slices know of one player before a game."""

    history: History = field(default_factory=lambda: NO_HISTORY)
    recent: dict = field(
        default_factory=lambda: {series: deque(maxlen=RECENT_GAMES) for series in Series}
    )
    totals: deque = field(default_factory=lambda: deque(maxlen=ROLE_GAMES + RECENT_GAMES))
    teams: deque = field(default_factory=lambda: deque(maxlen=RECENT_GAMES))

    def forecasts(
        self, game: SkaterGame, means: Mapping[tuple[Series, str], float]
    ) -> dict[str, dict[Series, float]]:
        model = predict(self.history, game.group, means, SETTINGS)
        found: dict[str, dict[Series, float]] = {MODEL: model, "last_game": {}, "last_10": {}}
        for series in model:
            recent = self.recent[series]
            mean = means[(series, game.group)]
            found["last_game"][series] = recent[-1] if recent else mean
            found["last_10"][series] = fmean(recent) if recent else mean
        return found

    def add(self, game: SkaterGame) -> None:
        self.history = advance(self.history, game, SETTINGS)
        for series in Series:
            value = game.value(series)
            if value is not None:
                self.recent[series].append(value)
        self.totals.append(game.seconds)
        self.teams.append(franchise(game.team))


def _baseline_leagues(
    games: Iterable[SkaterGame], league: League, season: int, players: dict[int, _Player]
) -> dict[str, League]:
    """Replay the games before ``season``, and return each baseline with its own spreads."""
    training = training_seasons(season)
    squares: dict[str, dict] = {name: defaultdict(list) for name in BASELINES}
    for game in games:
        player = players[game.nhl_id]
        if game.season in training:
            found = player.forecasts(game, league.means)
            for name in BASELINES:
                for series, forecast in found[name].items():
                    value = game.value(series)
                    if value is not None:
                        band = band_of(player.history[series].games)
                        squares[name][(series, game.group, band)].append((value - forecast) ** 2)
        player.add(game)
    return {
        name: League(league.means, league.targets, spreads_of(squares[name]), league.seasons)
        for name in BASELINES
    }


class _Table:
    """The summed scores of each series, slice, game, and estimator."""

    def __init__(self) -> None:
        self.cells: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: [0.0] * 5)))

    def add(self, where: tuple, game: tuple, name: str, observed: float, forecast: tuple) -> None:
        mean, sd = forecast
        low, high = central_interval(mean, sd)
        cell = self.cells[where][game][name]
        cell[0] += 1
        cell[1] += abs(observed - mean)
        cell[2] += normal_log_score(observed, mean, sd)
        cell[3] += low <= observed <= high
        cell[4] += high - low


def _score_game(
    rows: Sequence[SkaterGame],
    leagues: Mapping[str, League],
    players: Mapping[int, _Player],
    table: _Table,
) -> tuple[int, int]:
    """Add the scores of one game. Return its team games, and those outside the roster range."""
    league = leagues[MODEL]
    teams: dict[str, list] = defaultdict(list)
    for row in rows:
        player = players[row.nhl_id]
        key = (row.season, row.start, row.game_id)
        found = player.forecasts(row, league.means)
        slices = ("all", row.group) + slices_of(
            list(player.totals), player.history[Series.ALL].games, player.teams, row.team
        )
        teams[row.team].append((row, found[MODEL]))
        for name, series in ((n, s) for n in ESTIMATORS for s in found[n]):
            value = row.value(series)
            if value is None:
                continue
            games = player.history[series].games
            forecast = (found[name][series], leagues[name].spread(series, row.group, games))
            for part in slices:
                table.add((series, part), key, name, value, forecast)
    for team in teams.values():
        _score_scaled(team, league, players, table)
    outside = sum(not MIN_ROSTER <= len(team) <= MAX_ROSTER for team in teams.values())
    return len(teams), outside


def _score_scaled(
    team: Sequence[tuple], league: League, players: Mapping[int, _Player], table: _Table
) -> None:
    """Score one team game scaled over the skaters who did dress."""
    # Every strength state is scaled over the roster, and a row with no split takes its
    # share of each state, because the targets name the states.
    scaled = scale_team([means for _, means in team], league.targets)
    for (row, _), means in zip(team, scaled, strict=True):
        player = players[row.nhl_id]
        for series, mean in means.items():
            value = row.value(series)
            if value is not None:
                sd = league.spread(series, row.group, player.history[series].games)
                key = (row.season, row.start, row.game_id)
                table.add((series, "all"), key, SCALED, value, (mean, sd))


def _score_season(games: Sequence[SkaterGame], season: int, table: _Table) -> dict[str, int]:
    first = history_start(season)
    league = fit_league(games, season, SETTINGS)
    players: dict[int, _Player] = defaultdict(_Player)
    earlier = [g for g in games if first <= g.season < season]
    leagues = {MODEL: league, **_baseline_leagues(earlier, league, season, players)}
    scored = [g for g in games if g.season == season]
    team_games = outside = 0
    for _, found in groupby(scored, key=lambda g: g.game_id):
        rows = list(found)
        scaled, odd = _score_game(rows, leagues, players, table)
        team_games += scaled
        outside += odd
        for row in rows:
            players[row.nhl_id].add(row)
    return {
        "games": len({g.game_id for g in scored}),
        "rows": len(scored),
        "rows_with_split": sum(g.split is not None for g in scored),
        "team_games_scaled": team_games,
        "team_games_outside_roster": outside,
    }


def _difference(values: Sequence[float]) -> dict[str, Any]:
    if bootstrap_problem(len(values)) is not None:
        return {"mean_difference": fmean(values), "interval": None}
    return {
        "mean_difference": fmean(values),
        "interval": list(block_bootstrap_mean_ci(values, TAIL)),
    }


def _paired(games: Sequence[Mapping], first: str, second: str) -> dict[str, Any]:
    """Return the per-game difference of two estimators in absolute error and log score."""
    return {
        label: _difference(
            [(g[first][index] - g[second][index]) / g[first][0] for g in games if first in g]
        )
        for label, index in (("mae", 1), ("log_score", 2))
    }


def _summary(cells: Mapping, seasons: tuple[int, int]) -> dict[str, Any] | None:
    keys = sorted(key for key in cells if seasons[0] <= key[0] <= seasons[1])
    if not keys:
        return None
    games = [cells[key] for key in keys]
    names = [name for name in (*ESTIMATORS, SCALED) if name in games[0]]
    estimators = {}
    for name in names:
        total = [math.fsum(g[name][index] for g in games if name in g) for index in range(5)]
        estimators[name] = {
            "mae": total[1] / total[0],
            "log_score": total[2] / total[0],
            "coverage": total[3] / total[0],
            "width": total[4] / total[0],
        }
    pairs = [(MODEL, baseline) for baseline in BASELINES]
    if SCALED in names:
        pairs.append((SCALED, MODEL))
    return {
        "games": len(games),
        "rows": int(math.fsum(g[MODEL][0] for g in games)),
        "estimators": estimators,
        "differences": {f"{a}_minus_{b}": _paired(games, a, b) for a, b in pairs},
    }


def verdict(differences: Mapping[str, Any]) -> str:
    """Return the registered reading: both intervals of the error difference are below 0."""
    intervals = [differences[f"{MODEL}_minus_{name}"]["mae"]["interval"] for name in BASELINES]
    if any(interval is None for interval in intervals):
        return "no verdict: too few games"
    return "supported" if all(high < 0 for _, high in intervals) else "not supported"


def evaluate(games: Iterable[SkaterGame], plan: Plan = DEFAULT_PLAN) -> dict[str, Any]:
    """Return the coverage, the scores, and the verdict of each series.

    No game after the last scored season is read.
    """
    read = sorted(
        (g for g in games if g.season <= plan.score[1]),
        key=lambda g: (g.start, g.game_id, g.nhl_id),
    )
    seasons = sorted({g.season for g in read if g.season >= plan.score[0]})
    table = _Table()
    coverage = {str(season): _score_season(read, season, table) for season in seasons}
    scores: dict[str, dict] = {"primary": {}, "all": {}}
    for (series, part), cells in sorted(table.cells.items()):
        for scope, bounds in (("primary", plan.primary), ("all", plan.score)):
            found = _summary(cells, bounds)
            if found is not None:
                scores[scope].setdefault(series.value, {})[part] = found
    verdicts = {
        series: verdict(parts["all"]["differences"]) for series, parts in scores["primary"].items()
    }
    return {"coverage": coverage, "scores": scores, "verdicts": verdicts}
