"""Read the stored histories and give each game its three #78 candidate values.

A value reads only games that were over at the start of its own game, and no season after
the last one that the caller names.
"""

import math
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from market_gap_features import (
    GoaliePrior,
    GoalieSeason,
    RatingRow,
    Ratings,
    decayed_share,
    fit_ratings,
    posterior,
)

from hockey_model.game_model.goalies import boxscore_starter, resolve_goalie
from hockey_model.game_model.training import game_input
from hockey_model.sources.nhl import GameRow
from hockey_model.sources.teams import franchise
from hockey_model.store.reads import RESULT_DELAY, player_catalog
from hockey_model.store.timestamps import parse_iso_utc

REFIT_EVERY = timedelta(days=7)
_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class TeamGame:
    """One team in one final game, with MoneyPuck expected goals."""

    game_id: int
    season: int
    start: datetime
    team: str
    opponent: str
    home: bool
    xg_for: float
    xg_against: float
    goals_for: int


@dataclass(frozen=True, slots=True)
class GoalieGame:
    """One goalie appearance, with MoneyPuck expected goals against."""

    season: int
    start: datetime
    nhl_id: int
    xg_against: float
    goals_against: int


@dataclass(frozen=True, slots=True)
class GameRating:
    """The rating feature of one game, and the goal means of the same fit."""

    difference: float
    home_mean: float
    away_mean: float


def _team_game(row: Sequence) -> TeamGame:
    game_id, season, start, team, xg_for, xg_against, home, away, scored, allowed, last = row
    if franchise(team) not in (franchise(home), franchise(away)):
        raise ValueError(
            f"read team game {game_id}: team {team!r} is not {home!r} or {away!r}; "
            "refresh the MoneyPuck rows"
        )
    at_home = franchise(team) == franchise(home)
    goals, other = (scored, allowed) if at_home else (allowed, scored)
    # The score of a shootout winner holds one goal that nobody scored in play.
    if last == "SO" and goals > other:
        goals -= 1
    opponent = away if at_home else home
    return TeamGame(
        game_id,
        season,
        parse_iso_utc(start),
        franchise(team),
        franchise(opponent),
        at_home,
        xg_for,
        xg_against,
        goals,
    )


def load_team_games(conn: sqlite3.Connection, last_season: int) -> list[TeamGame]:
    """Return every team game through ``last_season``, oldest first."""
    cursor = conn.execute(
        "SELECT g.game_id, g.season, g.start_utc, m.team, m.xg_for, m.xg_against,"
        " g.home, g.away, g.home_score, g.away_score, g.last_period"
        " FROM latest_mp_team_games m JOIN latest_final_games g ON g.game_id = m.game_id"
        " WHERE g.season <= ? ORDER BY g.start_utc, g.game_id, m.team",
        (last_season,),
    )
    return [_team_game(row) for row in cursor]


def load_goalie_games(conn: sqlite3.Connection, last_season: int) -> list[GoalieGame]:
    """Return every goalie appearance through ``last_season``, oldest first."""
    cursor = conn.execute(
        "SELECT g.season, g.start_utc, m.nhl_id, m.xg_against, m.goals_against"
        " FROM latest_mp_goalie_games m JOIN latest_final_games g ON g.game_id = m.game_id"
        " WHERE g.season <= ? ORDER BY g.start_utc, g.game_id, m.nhl_id",
        (last_season,),
    )
    return [GoalieGame(s, parse_iso_utc(t), n, x, a) for s, t, n, x, a in cursor]


def _known_at(starts: Sequence[datetime], start: datetime) -> int:
    """Return how many of the sorted ``starts`` were over when a game started."""
    return bisect_right(starts, start - RESULT_DELAY)


def xg_decay_values(
    games: Sequence[GameRow],
    history: Sequence[TeamGame],
    half_life_games: float,
    prior_xg: float,
) -> dict[int, float]:
    """Return home minus away decayed expected-goals share. No share gives 0 (neutral)."""
    by_team: dict[str, list[TeamGame]] = defaultdict(list)
    for row in history:
        by_team[row.team].append(row)
    starts = {team: [r.start for r in rows] for team, rows in by_team.items()}
    # A weight under this many half-lives is below one in a thousand.
    depth = math.ceil(10 * half_life_games)

    def share(team: str, start: datetime) -> float | None:
        end = _known_at(starts.get(team, []), start)
        rows = by_team.get(team, [])[max(0, end - depth) : end]
        newest = [(r.xg_for, r.xg_against) for r in reversed(rows)]
        return decayed_share(newest, half_life_games, prior_xg)

    values: dict[int, float] = {}
    for game in games:
        home = share(franchise(game.home), game.start)
        away = share(franchise(game.away), game.start)
        values[game.game_id] = 0.0 if home is None or away is None else home - away
    return values


def _fit_at(
    checkpoint: datetime,
    history: Sequence[TeamGame],
    starts: Sequence[datetime],
    ridge: float,
    half_life_days: float,
) -> Ratings:
    rows = [
        RatingRow(r.team, r.opponent, r.home, r.xg_for, (checkpoint - r.start) / _DAY)
        for r in history[: _known_at(starts, checkpoint)]
    ]
    return fit_ratings(rows, ridge, half_life_days)


def rating_values(
    games: Sequence[GameRow],
    history: Sequence[TeamGame],
    *,
    ridge: float,
    half_life_days: float,
) -> dict[int, GameRating]:
    """Return each game's ratings from the newest weekly fit at or before its start."""
    starts = [r.start for r in history]
    ordered = sorted(games, key=lambda g: (g.start, g.game_id))
    values: dict[int, GameRating] = {}
    checkpoint: datetime | None = None
    fit = Ratings(0.0, 0.0, {}, {})
    for game in ordered:
        if checkpoint is None or game.start >= checkpoint + REFIT_EVERY:
            weeks = 0 if checkpoint is None else (game.start - checkpoint) // REFIT_EVERY
            checkpoint = game.start if checkpoint is None else checkpoint + weeks * REFIT_EVERY
            fit = _fit_at(checkpoint, history, starts, ridge, half_life_days)
        home, away = franchise(game.home), franchise(game.away)
        values[game.game_id] = GameRating(
            fit.difference(home, away),
            fit.mean(home, away, home=True),
            fit.mean(away, home, home=False),
        )
    return values


def starter_ids(
    conn: sqlite3.Connection, games: Sequence[GameRow], *, guess: bool
) -> dict[int, tuple[int | None, int | None]]:
    """Return the home and away starter of each game.

    ``guess`` ignores the boxscore and the goalie reads, as the backtest guess run does.
    """
    catalog = player_catalog(conn)

    def starter(game: GameRow, team: str) -> int | None:
        wanted = game_input(game)
        if guess:
            start, _ = resolve_goalie(
                conn,
                wanted,
                team,
                game.start,
                use_reads=False,
                use_boxscore=False,
                catalog=catalog,
            )
        else:
            start = boxscore_starter(conn, wanted, team, catalog)
        return None if start is None else start.player.nhl_id

    return {g.game_id: (starter(g, g.home), starter(g, g.away)) for g in games}


def _by_goalie(history: Sequence[GoalieGame]) -> dict[int, list[GoalieGame]]:
    grouped: dict[int, list[GoalieGame]] = defaultdict(list)
    for row in history:
        grouped[row.nhl_id].append(row)
    return grouped


def _appearances(rows: Sequence[GoalieGame], cutoff: datetime) -> list[tuple[float, int, float]]:
    return [(r.xg_against, r.goals_against, (cutoff - r.start) / _DAY) for r in rows]


def goalie_values(
    games: Sequence[GameRow],
    starters: Mapping[int, tuple[int | None, int | None]],
    history: Sequence[GoalieGame],
    prior: GoaliePrior,
    half_life_days: float | None,
) -> dict[int, float]:
    """Return home minus away posterior talent. A missing starter gives 0 (neutral)."""
    grouped = _by_goalie(history)
    starts = {goalie: [r.start for r in rows] for goalie, rows in grouped.items()}

    def talent(nhl_id: int, game: GameRow) -> float:
        rows = grouped.get(nhl_id, [])[: _known_at(starts.get(nhl_id, []), game.start)]
        new = not rows or rows[0].season >= game.season
        seen = _appearances(rows, game.start)
        return posterior(seen, prior.mean(new), prior.strength, half_life_days)[0]

    values: dict[int, float] = {}
    for game in games:
        home, away = starters[game.game_id]
        if home is None or away is None:
            values[game.game_id] = 0.0
        else:
            values[game.game_id] = talent(home, game) - talent(away, game)
    return values


def goalie_seasons(history: Sequence[GoalieGame], first: int, last: int) -> list[GoalieSeason]:
    """Return one total for each goalie and season from ``first`` through ``last``."""
    totals: list[GoalieSeason] = []
    for rows in _by_goalie(history).values():
        for season in sorted({r.season for r in rows if first <= r.season <= last}):
            mine = [r for r in rows if r.season == season]
            saved = sum(r.xg_against - r.goals_against for r in mine)
            exposure = sum(r.xg_against for r in mine)
            totals.append(GoalieSeason(saved, exposure, rows[0].season == season))
    return totals


def next_season_nll(
    history: Sequence[GoalieGame],
    prior: GoaliePrior,
    half_life_days: float | None,
    seasons: tuple[int, int],
) -> float:
    """Return the negative log likelihood of each season's saves given the earlier games."""
    total = 0.0
    for rows in _by_goalie(history).values():
        for season in sorted({r.season for r in rows if seasons[0] <= r.season <= seasons[1]}):
            mine = [r for r in rows if r.season == season]
            earlier = [r for r in rows if r.season < season]
            exposure = sum(r.xg_against for r in mine)
            if exposure <= 0:
                continue
            saved = sum(r.xg_against - r.goals_against for r in mine)
            seen = _appearances(earlier, mine[0].start)
            mean, variance = posterior(
                seen, prior.mean(not earlier), prior.strength, half_life_days
            )
            spread = exposure + exposure**2 * variance
            miss = (saved - mean * exposure) ** 2 / spread
            total += 0.5 * (math.log(2 * math.pi * spread) + miss)
    return total
