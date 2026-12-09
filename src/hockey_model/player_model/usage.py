"""Read the skater games of the store, with the ice time of each strength state (#55).

The total comes from the boxscore. The strength states come from the stints of a game whose
event status is ``reconciled``, or ``provisional`` with every check passed. The newest games
are often provisional, and they carry the present role of a player. The reader makes no write.
Design: docs/design/toi-forecast.md
"""

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime

from hockey_model.player_model.toi_state import SkaterGame
from hockey_model.reconcile_toi import TOI_TOLERANCE_S, stint_strengths
from hockey_model.sources.nhl import GameRow
from hockey_model.store.reads import final_games_before
from hockey_model.store.strength_reads import GAME_TYPES, RECONCILED, stints_by_game
from hockey_model.types import HockeyModelError

PROVISIONAL = "provisional"
GOALIE_GROUP = "G"
_GROUPS = {"C": "F", "L": "F", "R": "F", "D": "D", "G": GOALIE_GROUP}


def player_groups(conn: sqlite3.Connection) -> dict[int, str]:
    """Return the position group, ``F``, ``D``, or ``G``, of each stored player.

    The store holds no position history, so the newest position is a fixed fact of the player.
    """
    rows = conn.execute("SELECT nhl_id, position FROM latest_players")
    return {nhl_id: _GROUPS[position] for nhl_id, position in rows if position in _GROUPS}


def _all_passed(game_id: int, notes: str) -> bool:
    """Return whether every check of the notes passed. Notes with no check are damaged."""
    try:
        passed = [note["passed"] for note in json.loads(notes)]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise _damaged_notes(game_id, str(exc)) from exc
    if not passed or not all(isinstance(value, bool) for value in passed):
        raise _damaged_notes(game_id, "no check, or a result that is not true or false")
    return all(passed)


def _damaged_notes(game_id: int, reason: str) -> HockeyModelError:
    return HockeyModelError(
        f"read the event status of game {game_id}: the check notes are damaged ({reason}); "
        "run `hockey-model store reconcile` for the game again"
    )


def _split_games(conn: sqlite3.Connection, wanted: Mapping[int, GameRow]) -> dict[int, GameRow]:
    """Return the wanted games whose stints can be read."""
    rows = conn.execute("SELECT game_id, status, notes FROM latest_event_status")
    return {
        game_id: wanted[game_id]
        for game_id, status, notes in rows
        if game_id in wanted
        and (status == RECONCILED or (status == PROVISIONAL and _all_passed(game_id, notes)))
    }


def _splits(
    conn: sqlite3.Connection, wanted: Mapping[int, GameRow]
) -> dict[int, dict[int, tuple[int, int, int]]]:
    """Return the ``ev``, ``pp``, and ``sh`` seconds of each skater of each readable game."""
    readable = _split_games(conn, wanted)
    found = {}
    for game_id, stints in stints_by_game(conn, readable):
        found[game_id] = {
            player: (row.es_seconds, row.pp_seconds, row.sh_seconds)
            for player, row in stint_strengths(stints, {}).items()
        }
    bare = sorted(set(readable) - set(found))
    if bare:
        raise HockeyModelError(
            f"read stints: game {bare[0]} passed its checks and has no stints "
            f"({len(bare)} such games); run `hockey-model store reconcile` for them again"
        )
    return found


def _split_of(
    split: Mapping[int, tuple[int, int, int]] | None, nhl_id: int, seconds: int
) -> tuple[int, int, int] | None:
    """Return the strength seconds of one skater, or None when the stints cannot say.

    A skater who is not in the stints played no time only when the boxscore agrees.
    """
    if split is None:
        return None
    if nhl_id in split:
        return split[nhl_id]
    return (0, 0, 0) if seconds <= TOI_TOLERANCE_S else None


def _skater_rows(
    conn: sqlite3.Connection, wanted: Mapping[int, GameRow]
) -> Sequence[tuple[int, str, int, int]]:
    if not wanted:
        return []
    cursor = conn.execute(
        "SELECT game_id, team, nhl_id, toi_seconds FROM skater_games WHERE game_id BETWEEN ? AND ?",
        (min(wanted), max(wanted)),
    )
    return [row for row in cursor if row[0] in wanted]


def skater_games(
    conn: sqlite3.Connection, seasons: tuple[int, int], before: datetime
) -> list[SkaterGame]:
    """Return the skater games of ``seasons`` that were over at ``before``, oldest first.

    ``seasons`` holds the first and the last season, both included. Only the regular season
    and the playoffs count.
    """
    wanted = {
        game.game_id: game
        for game in final_games_before(conn, before)
        if game.game_type in GAME_TYPES and seasons[0] <= game.season <= seasons[1]
    }
    groups, splits = player_groups(conn), _splits(conn, wanted)
    found = []
    for game_id, team, nhl_id, seconds in _skater_rows(conn, wanted):
        group = groups.get(nhl_id)
        # The feed can list a backup goalie among the skaters, and goalies are out of scope.
        if group == GOALIE_GROUP:
            continue
        if group is None:
            raise _no_group(conn, game_id, nhl_id)
        if seconds is None:
            raise HockeyModelError(
                f"read skater games: player {nhl_id} of game {game_id} has no ice time "
                "stored; run `hockey-model refresh` for the game again"
            )
        game = wanted[game_id]
        split = _split_of(splits.get(game_id), nhl_id, seconds)
        found.append(
            SkaterGame(game_id, game.season, game.start, team, nhl_id, group, seconds, split)
        )
    return sorted(found, key=lambda row: (row.start, row.game_id, row.nhl_id))


def _no_group(conn: sqlite3.Connection, game_id: int, nhl_id: int) -> HockeyModelError:
    row = conn.execute("SELECT position FROM latest_players WHERE nhl_id = ?", (nhl_id,)).fetchone()
    who = f"read skater games: player {nhl_id} of game {game_id}"
    if row is None or row[0] is None:
        return HockeyModelError(
            f"{who} has no position; run `hockey-model refresh` to read the player again"
        )
    return HockeyModelError(
        f"{who} has the position {row[0]!r}, which is not one of {', '.join(_GROUPS)}; "
        "repair the players row, or add the code to the position groups"
    )
