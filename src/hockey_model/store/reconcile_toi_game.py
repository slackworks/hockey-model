"""Checks 3 and 4 of the reconciliation, for one stored game (#35).

Check 3 compares the merged shift time of each skater with the newest boxscore revision.
Check 4 compares the time on ice by strength of the ESPN skaters of the sample with the stints.
The ESPN table holds no NHL id, so this module joins each skater to the roster of the game.
Design: docs/design/pbp-shift-dataset.md
"""

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from hockey_model.reconcile import CheckResult
from hockey_model.reconcile_toi import (
    EspnStrength,
    SkaterToi,
    StintStrength,
    check_shift_toi,
    check_strength_toi,
    merged_shift_counts,
    stint_strengths,
)
from hockey_model.stints import GOALIE, Interval, merge_intervals
from hockey_model.store.boxscore_revisions import (
    COMPLETE,
    LATEST,
    MISMATCHED,
    boxscore_rows,
)
from hockey_model.store.espn_join import join_skaters
from hockey_model.store.espn_summary_read import (
    NO_SUMMARY,
    newest_summary,
    reason_for_no_rows,
)
from hockey_model.store.stint_build import GameInputs, GameStints

_INCOMPLETE = "the newest boxscore revision is incomplete"
_MISMATCHED = "the newest boxscore revision names another game or teams"
_NO_BOXSCORE_TIME = "the newest boxscore revision gives no time on ice for a skater"


def _merged_seconds(intervals: Iterable[Interval]) -> dict[int, int]:
    """Return the merged shift time of each player of ``intervals``."""
    merged, _ = merge_intervals(intervals)
    seconds: dict[int, int] = {}
    for interval in merged:
        seconds[interval.player_id] = (
            seconds.get(interval.player_id, 0) + interval.end - interval.start
        )
    return seconds


def _goalie_ids(inputs: GameInputs) -> set[int]:
    """Return the players of the game that the roster names as a goalie."""
    return {player for player, position in inputs.positions.items() if position == GOALIE}


def skater_times(conn: sqlite3.Connection, inputs: GameInputs) -> list[SkaterToi] | CheckResult:
    """Return the merged shift time and the boxscore time of each skater of the game.

    A goalie is left out, because the boxscore skater lines hold no goalie. A player of the
    shift chart that the boxscore does not name is a skater with no time on ice. A boxscore that
    cannot give the times returns the failed result that names the reason.
    """
    revision = boxscore_rows(conn, inputs.game_id, policy=LATEST)
    if revision is None:
        return CheckResult("shift_toi", False, {"reason": "the game has no boxscore"})
    if revision.completeness != COMPLETE:
        return CheckResult("shift_toi", False, {"reason": _INCOMPLETE})
    if revision.identity == MISMATCHED:
        return CheckResult("shift_toi", False, {"reason": _MISMATCHED})
    seconds = _merged_seconds(inputs.intervals)
    skaters: list[SkaterToi] = []
    unnamed: list[int] = []
    for line in revision.skaters:
        if line.toi_seconds is None:
            unnamed.append(line.nhl_id)
        else:
            skaters.append(SkaterToi(line.nhl_id, seconds.pop(line.nhl_id, 0), line.toi_seconds))
    if unnamed:
        return CheckResult("shift_toi", False, {"reason": _NO_BOXSCORE_TIME, "players": unnamed})
    goalies = _goalie_ids(inputs)
    skaters.extend(
        SkaterToi(player, time, 0)
        for player, time in sorted(seconds.items())
        if player not in goalies
    )
    return skaters


def shift_toi(conn: sqlite3.Connection, inputs: GameInputs) -> CheckResult:
    """Check 3: the merged shift time of each skater is within the tolerance of its boxscore line.

    A player of the shift chart that the boxscore does not name has no time on ice, and the check
    then fails unless the shift time is within the tolerance of zero.
    """
    skaters = skater_times(conn, inputs)
    return skaters if isinstance(skaters, CheckResult) else check_shift_toi(skaters)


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


@dataclass(frozen=True, slots=True)
class StrengthPairs:
    """The ESPN skaters of a game, the stints of the same skaters, and the unjoined skaters."""

    espn: list[EspnStrength]
    stints: dict[int, StintStrength]
    unjoined: list[Mapping[str, object]]


def strength_pairs(conn: sqlite3.Connection, built: GameStints) -> StrengthPairs | CheckResult:
    """Return the ESPN time on ice by strength beside the time of the stints.

    A game with no ESPN summary has no pairs, and the result says so, as the team check does. A
    newest summary that was refused has no rows, and the result fails. A newest read that failed
    reports its status, so an older summary cannot hide the failure.
    """
    newest = newest_summary(conn, built.inputs.game_id)
    if newest is None:
        return CheckResult("strength_toi", True, {"skipped": NO_SUMMARY})
    if not newest.usable:
        return CheckResult("strength_toi", False, {"reason": reason_for_no_rows(newest)})
    rows = _espn_rows(conn, newest.obs_id)
    inputs = built.inputs
    join, unjoined = join_skaters(
        [(espn_id, name, team) for espn_id, name, team, *_ in rows],
        _roster_names(conn, inputs),
        (inputs.home, inputs.away),
    )
    shifts = merged_shift_counts(inputs.intervals, _goalie_ids(inputs))
    stints = stint_strengths(built.stints.stints, shifts)
    return StrengthPairs(_strengths(rows, join), stints, list(unjoined))


def strength_toi(conn: sqlite3.Connection, built: GameStints) -> CheckResult:
    """Check 4: the stints give the ESPN time on ice by strength, and the merged shift count."""
    pairs = strength_pairs(conn, built)
    if isinstance(pairs, CheckResult):
        return pairs
    return check_strength_toi(pairs.espn, pairs.stints, unjoined=pairs.unjoined)
