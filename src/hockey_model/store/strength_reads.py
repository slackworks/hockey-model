"""Read the strength totals of the reconciled final games from the stints and events (#41).

Only a game whose event status is ``reconciled`` is read. Every check that can fail also puts
the time of a strength class in doubt. A game that is left out is counted with its reason.
The reader makes no write. Design: docs/design/strength-rates.md
"""

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby

from hockey_model.game_model.strength_classes import GoalMark, game_totals, totals_problem
from hockey_model.game_model.strength_rates import StrengthGame
from hockey_model.sources.nhl import GameRow
from hockey_model.stints import Stint
from hockey_model.store.reads import LATEST_GAME, final_games_before

# The NHL game types of the regular season and of the playoffs.
GAME_TYPES = (2, 3)
# The digits of a situation code are the away goalie, the away skaters, the home skaters, and
# the home goalie. These two codes are a penalty shot.
PENALTY_SHOT_CODES = frozenset({"0101", "1010"})
RECONCILED = "reconciled"
NO_STATUS = "no event status"
NO_GOAL_PLACE = "a goal has no team or no clock time"
NOT_RECONCILED_TOTALS = "the strength totals do not reconcile"

_Goal = tuple[int, int | None, str | None, str | None]


@dataclass(frozen=True, slots=True)
class StrengthRead:
    """The games with usable strength totals, and a count of the others by season and reason."""

    games: tuple[StrengthGame, ...]
    excluded: Mapping[tuple[int, str], int]


def _goals(conn: sqlite3.Connection) -> dict[int, list[_Goal]]:
    found: dict[int, list[_Goal]] = {}
    for game_id, *goal in conn.execute(
        "SELECT game_id, period, game_second, owner_team, situation_code FROM latest_pbp_events"
        " WHERE type = 'goal' AND period_type != 'SO'"
    ):
        found.setdefault(game_id, []).append(tuple(goal))
    return found


def _stint(row: Sequence) -> Stint:
    period, start, end, *players = row
    return Stint(period, start, end, *(tuple(json.loads(ids)) for ids in players))


def _stints_by_game(
    conn: sqlite3.Connection, wanted: Mapping[int, GameRow]
) -> Iterator[tuple[int, list[Stint]]]:
    """Yield the stints of one wanted game at a time, because all games do not fit in memory."""
    cursor = conn.execute(
        "SELECT game_id, period, start_second, end_second, home_skaters, away_skaters,"
        " home_goalies, away_goalies FROM latest_stints ORDER BY game_id, stint"
    )
    for game_id, rows in groupby(cursor, key=lambda row: row[0]):
        if game_id in wanted:
            yield game_id, [_stint(row[1:]) for row in rows]


def _marks(game: GameRow, goals: Sequence[_Goal]) -> list[GoalMark] | None:
    marks = []
    for period, second, owner, code in goals:
        if second is None or owner not in (game.home, game.away):
            return None
        marks.append(GoalMark(period, second, owner == game.home, code in PENALTY_SHOT_CODES))
    return marks


def _score_in_play(game: GameRow) -> tuple[int, int]:
    """Return the final score without the goal that a shootout adds to the winner."""
    home, away = game.home_score or 0, game.away_score or 0
    if game.last_period == "SO":
        return home - (home > away), away - (away > home)
    return home, away


def _strength_game(
    game: GameRow, stints: list[Stint], goals: Sequence[_Goal]
) -> StrengthGame | str:
    """Return the totals of a game, or the reason that leaves it out."""
    marks = _marks(game, goals)
    if marks is None:
        return NO_GOAL_PLACE
    try:
        home, away = game_totals(stints, marks)
    except ValueError:
        return NOT_RECONCILED_TOTALS
    if totals_problem(home, away, _score_in_play(game)) is not None:
        return NOT_RECONCILED_TOTALS
    return StrengthGame(game.game_id, game.season, game.start, game.home, game.away, home, away)


def strength_games(conn: sqlite3.Connection) -> StrengthRead:
    """Return the strength totals of every reconciled final game, oldest first."""
    finals = [g for g in final_games_before(conn, LATEST_GAME) if g.game_type in GAME_TYPES]
    status = dict(conn.execute("SELECT game_id, status FROM latest_event_status"))
    excluded: Counter[tuple[int, str]] = Counter()
    wanted: dict[int, GameRow] = {}
    for game in finals:
        found = status.get(game.game_id)
        if found == RECONCILED:
            wanted[game.game_id] = game
            continue
        excluded[(game.season, NO_STATUS if found is None else f"status {found}")] += 1
    goals = _goals(conn)
    without_stints = set(wanted)
    read: dict[int, StrengthGame] = {}
    for game_id, rows in _stints_by_game(conn, wanted):
        without_stints.remove(game_id)
        result = _strength_game(wanted[game_id], rows, goals.get(game_id, ()))
        if isinstance(result, str):
            excluded[(wanted[game_id].season, result)] += 1
        else:
            read[game_id] = result
    for game_id in without_stints:
        excluded[(wanted[game_id].season, NOT_RECONCILED_TOTALS)] += 1
    ordered = tuple(read[g.game_id] for g in finals if g.game_id in read)
    return StrengthRead(ordered, dict(excluded))
