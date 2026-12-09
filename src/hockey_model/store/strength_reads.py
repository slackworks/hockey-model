"""Read the strength totals of the reconciled final games from the stints and events (#41).

Only a game whose event status is ``reconciled`` is read. Every check that can fail also puts
the time of a strength class in doubt. A game that is left out is counted with its reason, and
a reconciled game that is left out also keeps its detail, because that points to a store or
code defect. The reader makes no write. Design: docs/design/strength-rates.md
"""

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby

from hockey_model.game_model.strength_classes import GoalMark, game_totals, totals_problem
from hockey_model.game_model.strength_rates import StrengthGame
from hockey_model.reconcile import goals_in_play
from hockey_model.sources.nhl import GameRow
from hockey_model.stints import Stint
from hockey_model.store.reads import LATEST_GAME, final_games_before

# The NHL game types of the regular season and of the playoffs.
GAME_TYPES = (2, 3)
# The digits of a situation code are the away goalie, the away skaters, the home skaters, and
# the home goalie. These two codes are a penalty shot.
PENALTY_SHOT_CODES = frozenset({"0101", "1010"})
REGULATION_S = 3600
# A regular season game that goes to a shootout plays the whole of its five minute overtime.
SHOOTOUT_GAME_S = 3900
RECONCILED = "reconciled"
NO_STATUS = "no event status"
NO_STINTS = "a reconciled game has no stints"
BAD_GOAL = "a goal has no team, clock time, or situation code"
NO_SCORE = "the final score is not usable"
NO_OWNER = "no stint owns a goal"
NOT_RECONCILED_TOTALS = "the strength totals do not reconcile"

_Goal = tuple[int, int | None, str | None, str | None]


@dataclass(frozen=True, slots=True)
class StrengthRead:
    """The games with usable strength totals, and the others.

    ``excluded`` counts them by season and reason. ``faults`` names each reconciled game that
    was left out, with the detail.
    """

    games: tuple[StrengthGame, ...]
    excluded: Mapping[tuple[int, str], int]
    faults: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _Fault:
    reason: str
    detail: str


def _goals(conn: sqlite3.Connection) -> dict[int, list[_Goal]]:
    found: dict[int, list[_Goal]] = {}
    for game_id, *goal in conn.execute(
        "SELECT game_id, period, game_second, owner_team, situation_code FROM latest_pbp_events"
        " WHERE type = 'goal' AND period_type != 'SO'"
    ):
        found.setdefault(game_id, []).append(tuple(goal))
    return found


def _stint(game_id: int, row: Sequence) -> Stint:
    period, start, end, *players = row
    try:
        return Stint(period, start, end, *(tuple(json.loads(ids)) for ids in players))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(
            f"read the stints of game {game_id}: a player list is damaged ({exc}); "
            "run store reconcile for the game again"
        ) from exc


def stints_by_game(
    conn: sqlite3.Connection, wanted: Mapping[int, GameRow]
) -> Iterator[tuple[int, list[Stint]]]:
    """Yield the stints of one wanted game at a time, because all games do not fit in memory."""
    if not wanted:
        return
    # The id range keeps a read of a few seasons from a scan of every stint.
    cursor = conn.execute(
        "SELECT game_id, period, start_second, end_second, home_skaters, away_skaters,"
        " home_goalies, away_goalies FROM latest_stints WHERE game_id BETWEEN ? AND ?"
        " ORDER BY game_id, stint",
        (min(wanted), max(wanted)),
    )
    for game_id, rows in groupby(cursor, key=lambda row: row[0]):
        if game_id in wanted:
            yield game_id, [_stint(game_id, row[1:]) for row in rows]


def _marks(game: GameRow, goals: Sequence[_Goal]) -> list[GoalMark] | None:
    marks = []
    for period, second, owner, code in goals:
        if second is None or code is None or owner not in (game.home, game.away):
            return None
        marks.append(GoalMark(period, second, owner == game.home, code in PENALTY_SHOT_CODES))
    return marks


def _game_seconds(game: GameRow, marks: Sequence[GoalMark]) -> int:
    """Return the playing time of a game: an overtime that no shootout follows ends on a goal."""
    if game.last_period == "REG":
        return REGULATION_S
    if game.last_period == "SO":
        return SHOOTOUT_GAME_S
    return max((mark.second for mark in marks), default=REGULATION_S)


def _strength_game(
    game: GameRow, stints: list[Stint], goals: Sequence[_Goal]
) -> StrengthGame | _Fault:
    """Return the totals of a game, or the fault that leaves it out."""
    marks = _marks(game, goals)
    if marks is None:
        return _Fault(BAD_GOAL, "run store reconcile again")
    score = goals_in_play(
        game.home, game.away, (game.home_score, game.away_score), game.last_period
    )
    if isinstance(score, str):
        return _Fault(NO_SCORE, score)
    try:
        home, away = game_totals(stints, marks)
    except ValueError as exc:
        return _Fault(NO_OWNER, str(exc))
    final = (score[game.home], score[game.away])
    problem = totals_problem(home, away, final, _game_seconds(game, marks))
    if problem is not None:
        return _Fault(NOT_RECONCILED_TOTALS, problem)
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
    results: dict[int, StrengthGame | _Fault] = {
        game_id: _strength_game(wanted[game_id], rows, goals.get(game_id, ()))
        for game_id, rows in stints_by_game(conn, wanted)
    }
    read: list[StrengthGame] = []
    faults: list[tuple[int, str]] = []
    for game_id, game in wanted.items():
        result = results.get(game_id, _Fault(NO_STINTS, "run store reconcile again"))
        if isinstance(result, _Fault):
            excluded[(game.season, result.reason)] += 1
            faults.append((game_id, f"{result.reason}: {result.detail}"))
        else:
            read.append(result)
    return StrengthRead(tuple(read), dict(excluded), tuple(faults))
