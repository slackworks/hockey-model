"""Checks 3 and 4 of the reconciliation, for one stored game (#35).

Check 3 compares the merged shift time of each skater with the newest boxscore revision.
Check 4 compares the time on ice by strength of the ESPN skaters of the sample with the stints.
The ESPN table holds no NHL id, so this module joins each skater to the roster of the game.
Design: docs/design/pbp-shift-dataset.md
"""

import sqlite3
from collections.abc import Iterable

from hockey_model.reconcile import CheckResult
from hockey_model.reconcile_toi import (
    EspnStrength,
    SkaterToi,
    check_shift_toi,
    check_strength_toi,
    merged_shift_counts,
    stint_strengths,
)
from hockey_model.stints import GOALIE, Interval, merge_intervals
from hockey_model.store.archive import OK, SHAPE_ERROR
from hockey_model.store.boxscore_revisions import (
    COMPLETE,
    LATEST,
    MISMATCHED,
    boxscore_rows,
)
from hockey_model.store.espn_join import join_skaters
from hockey_model.store.source_reads import ESPN_SUMMARY
from hockey_model.store.stint_build import GameInputs, GameStints

_INCOMPLETE = "the newest boxscore revision is incomplete"
_MISMATCHED = "the newest boxscore revision names another game or teams"
_NO_SUMMARY = (
    "no ESPN summary is stored for the game, because no ESPN event matched it "
    "or the summary is not read yet"
)
# A read that failed or that the store refused is the newest read of the game. The check reports
# it instead of an older summary, because an older summary hides the failure.
_FAILED_READ = "the newest ESPN summary read did not give rows: status {status}"
_NO_READ_SKATER = "the newest ESPN summary holds no skater row"


def _merged_seconds(intervals: Iterable[Interval]) -> dict[int, int]:
    """Return the merged shift time of each player of ``intervals``."""
    merged, _ = merge_intervals(intervals)
    seconds: dict[int, int] = {}
    for interval in merged:
        seconds[interval.player_id] = seconds.get(interval.player_id, 0) + interval.end
        seconds[interval.player_id] -= interval.start
    return seconds


def _goalie_ids(inputs: GameInputs) -> set[int]:
    """Return the players of the game that the roster names as a goalie."""
    return {player for player, position in inputs.positions.items() if position == GOALIE}


def shift_toi(conn: sqlite3.Connection, inputs: GameInputs) -> CheckResult:
    """Check 3: the merged shift time of each skater is within the tolerance of its boxscore line.

    A goalie is left out, because the boxscore skater lines hold no goalie. A player of the
    shift chart that the boxscore does not name is a skater with no time on ice, and the check
    then fails unless that time is within the tolerance of zero.
    """
    revision = boxscore_rows(conn, inputs.game_id, policy=LATEST)
    if revision is None:
        return CheckResult("shift_toi", False, {"reason": "the game has no boxscore"})
    if revision.completeness != COMPLETE:
        return CheckResult("shift_toi", False, {"reason": _INCOMPLETE})
    if revision.identity == MISMATCHED:
        return CheckResult("shift_toi", False, {"reason": _MISMATCHED})
    seconds = _merged_seconds(inputs.intervals)
    skaters = [
        SkaterToi(line.nhl_id, seconds.pop(line.nhl_id, 0), line.toi_seconds)
        for line in revision.skaters
    ]
    goalies = _goalie_ids(inputs)
    skaters.extend(
        SkaterToi(player, time, 0)
        for player, time in sorted(seconds.items())
        if player not in goalies
    )
    return check_shift_toi(skaters)


def _newest_summary(conn: sqlite3.Connection, game_id: int) -> tuple[int, str] | None:
    """Return the obs_id and status of the newest ESPN read of the game, whatever its status."""
    found = conn.execute(
        "SELECT o.obs_id, o.status FROM observations o"
        " WHERE o.source = ? AND o.key = ?"
        " ORDER BY o.fetched_at DESC, o.obs_id DESC LIMIT 1",
        (ESPN_SUMMARY, str(game_id)),
    ).fetchone()
    return None if found is None else (found[0], found[1])


def _espn_rows(conn: sqlite3.Connection, obs_id: int) -> list[tuple]:
    """Return the ESPN id, name, team, and time on ice of each skater of the summary."""
    return conn.execute(
        "SELECT espn_id, espn_name, team, toi, pp_toi, sh_toi, es_toi, shifts"
        " FROM espn_skater_toi WHERE obs_id = ?",
        (obs_id,),
    ).fetchall()


def _strengths(rows: list[tuple], join: dict[int, int]) -> list[EspnStrength]:
    """Return each ESPN skater of the summary that joins, under the NHL id it names."""
    return [
        EspnStrength(join[espn_id], toi, pp, sh, even, shifts)
        for espn_id, _, _, toi, pp, sh, even, shifts in rows
        if espn_id in join
    ]


def _roster_names(conn: sqlite3.Connection, inputs: GameInputs) -> list[tuple[int, str, str]]:
    """Return the NHL id, full name, and team of each roster player that the store names.

    The read joins ``latest_players``, so a player whose name changed since an older read joins
    under the newest spelling that the store holds.
    """
    return conn.execute(
        "SELECT r.player_id, p.full_name, r.team FROM pbp_roster r"
        " JOIN latest_players p ON p.nhl_id = r.player_id"
        " WHERE r.obs_id = ? AND p.full_name IS NOT NULL",
        (inputs.pbp_obs,),
    ).fetchall()


def strength_toi(conn: sqlite3.Connection, built: GameStints) -> CheckResult:
    """Check 4: the stints give the ESPN time on ice by strength, and the merged shift count.

    A game with no ESPN summary has no check to run, and the notes say so, as the team check
    does. A newest summary that was refused has no rows, and the check fails. A newest read that
    failed reports its status, so an older summary cannot hide the failure.
    """
    newest = _newest_summary(conn, built.inputs.game_id)
    if newest is None:
        return CheckResult("strength_toi", True, {"skipped": _NO_SUMMARY})
    obs_id, status = newest
    if status not in (OK, SHAPE_ERROR):
        return CheckResult("strength_toi", False, {"reason": _FAILED_READ.format(status=status)})
    rows = _espn_rows(conn, obs_id)
    if not rows:
        return CheckResult("strength_toi", False, {"reason": _NO_READ_SKATER})
    inputs = built.inputs
    join, unjoined = join_skaters(
        [(espn_id, name, team) for espn_id, name, team, *_ in rows],
        _roster_names(conn, inputs),
        (inputs.home, inputs.away),
    )
    shifts = merged_shift_counts(inputs.intervals, _goalie_ids(inputs))
    stints = stint_strengths(built.stints.stints, shifts)
    return check_strength_toi(_strengths(rows, join), stints, unjoined=unjoined)
