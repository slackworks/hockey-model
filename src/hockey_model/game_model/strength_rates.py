"""Shrunk scoring rates by strength, and the matched goal forecast of two teams (#41).

A rate is goals per second of team clock time. Only even strength at five skaters, the one
skater power play, and its penalty kill get a team rate. Every other class is too sparse for
one, so it uses the league rate. The module is pure.
Design: docs/design/strength-rates.md
"""

import math
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import NamedTuple

from hockey_model.game_model.strength_classes import StrengthClass, TeamTotals, mirror
from hockey_model.sources.teams import franchise
from hockey_model.store.reads import RESULT_DELAY

MIN_TEAM_GAMES = 10
# A forecast below this has no useful log, so the winner feature raises it to this.
MIN_GOALS = 0.1
_EV, _PP, _PK = StrengthClass.EV5, StrengthClass.PP1, StrengthClass.PK1


@dataclass(frozen=True, slots=True)
class StrengthGame:
    """One game with the strength totals of both teams."""

    game_id: int
    season: int
    start: datetime
    home: str
    away: str
    home_totals: TeamTotals
    away_totals: TeamTotals


@dataclass(frozen=True, slots=True)
class League:
    """The goals per second of each class, and the seconds of each class per team game."""

    rates: Mapping[StrengthClass, float]
    seconds: Mapping[StrengthClass, float]


@dataclass(frozen=True, slots=True)
class Settings:
    """The games of the team history, and the prior weights in seconds."""

    window: int
    k_ev: float
    k_st: float


class TeamSums(NamedTuple):
    """The totals of the newest games of one team. ``pk_ga`` is the goals against short."""

    games: int
    ev_gf: int
    ev_ga: int
    ev_sec: int
    pp_gf: int
    pp_sec: int
    pk_ga: int
    pk_sec: int


@dataclass(frozen=True, slots=True)
class TeamRates:
    """The shrunk rates of one team, in goals per second."""

    ev_off: float
    ev_def: float
    pp_off: float
    pk_def: float


@dataclass(frozen=True, slots=True)
class StrengthForecast:
    """The expected goals of each side. ``fallback`` says why they are the aggregate rates."""

    home_goals: float
    away_goals: float
    fallback: str | None = None

    @property
    def log_ratio(self) -> float:
        """Return the log of the home goals over the away goals."""
        return math.log(max(self.home_goals, MIN_GOALS) / max(self.away_goals, MIN_GOALS))


def _one_class(totals: TeamTotals) -> TeamTotals:
    return TeamTotals(
        {_EV: sum(totals.seconds.values())},
        {_EV: sum(totals.goals.values())} if totals.goals else {},
    )


def collapse(game: StrengthGame) -> StrengthGame:
    """Return ``game`` with all play in one class: the aggregate control of the evaluation."""
    return replace(
        game,
        home_totals=_one_class(game.home_totals),
        away_totals=_one_class(game.away_totals),
    )


def league_baseline(games: Iterable[StrengthGame]) -> League | None:
    """Return the league values of ``games``, or None when there is no game."""
    seconds: Counter[StrengthClass] = Counter()
    goals: Counter[StrengthClass] = Counter()
    team_games = 0
    for game in games:
        for totals in (game.home_totals, game.away_totals):
            team_games += 1
            seconds.update(totals.seconds)
            goals.update(totals.goals)
    if not team_games:
        return None
    return League(
        {c: goals[c] / s if s else 0.0 for c, s in seconds.items()},
        {c: s / team_games for c, s in seconds.items()},
    )


def _line(mine: TeamTotals, theirs: TeamTotals) -> tuple[int, ...]:
    """Return the ``TeamSums`` fields of one game after ``games``."""
    return (
        mine.goals.get(_EV, 0),
        theirs.goals.get(_EV, 0),
        mine.seconds.get(_EV, 0),
        mine.goals.get(_PP, 0),
        mine.seconds.get(_PP, 0),
        theirs.goals.get(mirror(_PK), 0),
        mine.seconds.get(_PK, 0),
    )


class StrengthHistory:
    """The running totals of each franchise, so that a window of games is one subtraction."""

    def __init__(self, games: Sequence[StrengthGame]) -> None:
        width = len(TeamSums._fields) - 1
        self._starts: dict[str, list[datetime]] = defaultdict(list)
        self._running: dict[str, list[tuple[int, ...]]] = defaultdict(lambda: [(0,) * width])
        for game in sorted(games, key=lambda g: (g.start, g.game_id)):
            sides = (
                (game.home, game.home_totals, game.away_totals),
                (game.away, game.away_totals, game.home_totals),
            )
            for team, mine, theirs in sides:
                key = franchise(team)
                last = self._running[key][-1]
                self._starts[key].append(game.start)
                self._running[key].append(
                    tuple(a + b for a, b in zip(last, _line(mine, theirs), strict=True))
                )

    def sums(self, team: str, cutoff: datetime, window: int) -> TeamSums:
        """Return the totals of the newest ``window`` games that were over at ``cutoff``."""
        key = franchise(team)
        end = bisect_right(self._starts.get(key, []), cutoff - RESULT_DELAY)
        first = max(end - window, 0)
        if not end:
            return TeamSums(*(0,) * len(TeamSums._fields))
        running = self._running[key]
        found = (high - low for high, low in zip(running[end], running[first], strict=True))
        return TeamSums(end - first, *found)


def _shrunk(goals: int, seconds: int, prior: float, league_rate: float) -> float:
    total = seconds + prior
    return (goals + prior * league_rate) / total if total else league_rate


def team_rates(sums: TeamSums, league: League, settings: Settings) -> TeamRates:
    """Return the rates of a team, each shrunk to the league rate of its class."""
    ev, pp = league.rates.get(_EV, 0.0), league.rates.get(_PP, 0.0)
    return TeamRates(
        ev_off=_shrunk(sums.ev_gf, sums.ev_sec, settings.k_ev, ev),
        ev_def=_shrunk(sums.ev_ga, sums.ev_sec, settings.k_ev, ev),
        pp_off=_shrunk(sums.pp_gf, sums.pp_sec, settings.k_st, pp),
        pk_def=_shrunk(sums.pk_ga, sums.pk_sec, settings.k_st, pp),
    )


def _goals(attack: TeamRates, defence: TeamRates, league: League) -> float:
    """Return the expected goals of the attacking side against the defending side."""
    matched = {_EV: (attack.ev_off, defence.ev_def), _PP: (attack.pp_off, defence.pk_def)}
    total = 0.0
    for strength, seconds in league.seconds.items():
        base = league.rates[strength]
        if strength in matched and base:
            offense, allowed = matched[strength]
            total += seconds * offense * allowed / base
        else:
            total += seconds * base
    return total


def matched_goals(home: TeamRates, away: TeamRates, league: League) -> tuple[float, float]:
    """Return the expected goals of the home side and of the away side."""
    return _goals(home, away, league), _goals(away, home, league)


@dataclass(frozen=True, slots=True)
class StrengthModel:
    """What a forecast reads: the team history, the league values, and the settings."""

    history: StrengthHistory
    league: League | None
    settings: Settings


def strength_forecast(
    model: StrengthModel,
    teams: tuple[str, str],
    cutoff: datetime,
    aggregate: Callable[[], tuple[float, float]],
) -> StrengthForecast:
    """Return the forecast of the home and away ``teams`` as known at ``cutoff``.

    ``aggregate`` gives the v1 goal rates. The forecast takes them, with a note, when the
    split data are missing.
    """
    league, settings = model.league, model.settings
    if league is None:
        return StrengthForecast(*aggregate(), "no reconciled game in the training seasons")
    sums = [model.history.sums(team, cutoff, settings.window) for team in teams]
    short = [t for t, s in zip(teams, sums, strict=True) if s.games < MIN_TEAM_GAMES]
    if short:
        note = f"{', '.join(short)}: fewer than {MIN_TEAM_GAMES} reconciled games"
        return StrengthForecast(*aggregate(), note)
    home, away = (team_rates(s, league, settings) for s in sums)
    return StrengthForecast(*matched_goals(home, away, league))
