"""The coverage of the event dataset: the status counts and the measured differences (#35).

The report holds, for each season, the count of final games by event status and the spread of
each difference that a reconciliation tolerance covers. A person reads the spreads to check that
a tolerance holds, and to set it again when the real data shows a reason. A spread covers the
settled games only, because a provisional game compares against inputs that the sources can
still change. Design: docs/design/pbp-shift-dataset.md
"""

import math
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from hockey_model.reconcile import CheckResult
from hockey_model.reconcile_toi import (
    EVEN_STRENGTH,
    POWER_PLAY,
    SHIFT_COUNT_TOLERANCE,
    SHORT_HANDED,
    STRENGTH_TOI_TOLERANCE_S,
    TOI_TOLERANCE_S,
    EspnStrength,
    StintStrength,
    strength_triples,
)
from hockey_model.store.db import StoreError
from hockey_model.store.reconcile_toi_game import skater_times, strength_pairs
from hockey_model.store.stint_build import build_game_stints, game_inputs

STATUSES = ("reconciled", "provisional", "incomplete")
UNREAD = "unread"
# The statuses of a game whose every input is settled. Only these games feed the spreads.
SETTLED = ("reconciled", "incomplete")
_STRENGTHS = (EVEN_STRENGTH, POWER_PLAY, SHORT_HANDED)
# A refusal key names a category of fault, not one game, so the counts stay readable.
_STINT_REFUSED = "the stints of the game could not be built"
_STORE_REFUSED = "the stored rows of the game could not be read"
_SUMMARY_REFUSED = "the ESPN summary gave no line"


def percentile(values: Sequence[int], pct: int) -> int:
    """Return the value at the nearest rank of ``pct`` percent in the sorted ``values``."""
    if not values:
        raise ValueError("percentile: no value; give at least one")
    if not 0 < pct <= 100:
        raise ValueError(f"percentile: {pct} is not above 0 and at most 100")
    if any(later < earlier for earlier, later in zip(values, values[1:], strict=False)):
        raise ValueError("percentile: the values are not sorted; sort them first")
    return values[math.ceil(pct / 100 * len(values)) - 1]


def _reason(result: CheckResult, fallback: str) -> str:
    """Return the reason that a failed check names, or ``fallback`` when it names none."""
    return str(result.detail.get("reason") or fallback)


def spread(differences: Sequence[int], tolerance: int) -> dict[str, int | None]:
    """Return the size of a set of absolute differences and how many pass the tolerance."""
    ordered = sorted(differences)
    if not ordered:
        return {"lines": 0, "median": None, "p95": None, "p99": None, "largest": None, "over": 0}
    return {
        "lines": len(ordered),
        "median": percentile(ordered, 50),
        "p95": percentile(ordered, 95),
        "p99": percentile(ordered, 99),
        "largest": ordered[-1],
        "over": sum(1 for d in ordered if d > tolerance),
    }


@dataclass(slots=True)
class _Season:
    """The counts and the differences of the games of one season."""

    games: Counter[str] = field(default_factory=Counter)
    measured: int = 0
    shift_toi: list[int] = field(default_factory=list)
    shift_toi_refused: Counter[str] = field(default_factory=Counter)
    strength: dict[str, list[int]] = field(default_factory=lambda: {s: [] for s in _STRENGTHS})
    shift_count: Counter[int] = field(default_factory=Counter)
    espn_games: int = 0
    espn_unjoined: int = 0
    espn_refused: Counter[str] = field(default_factory=Counter)

    def add(self, other: _Season) -> None:
        """Add the counts and the differences of ``other``."""
        self.games.update(other.games)
        self.measured += other.measured
        self.shift_toi.extend(other.shift_toi)
        self.shift_toi_refused.update(other.shift_toi_refused)
        for strength, values in other.strength.items():
            self.strength[strength].extend(values)
        self.shift_count.update(other.shift_count)
        self.espn_games += other.espn_games
        self.espn_unjoined += other.espn_unjoined
        self.espn_refused.update(other.espn_refused)


def strength_differences(
    espn: Sequence[EspnStrength], stints: dict[int, StintStrength]
) -> tuple[dict[str, list[int]], Counter[int]]:
    """Return the absolute differences by strength, and the count of each shift count gap.

    A skater counts at a strength when the summary or the stints show time there, so a skater with
    no time on either side adds nothing. A skater with no stint is left out, as the check does.
    """
    by_strength: dict[str, list[int]] = {s: [] for s in _STRENGTHS}
    gaps: Counter[int] = Counter()
    for row in espn:
        mine = stints.get(row.player)
        if mine is None:
            continue
        for strength, theirs, ours in strength_triples(row, mine):
            if theirs or ours:
                by_strength[strength].append(abs(ours - theirs))
        gaps[mine.shifts - row.shifts] += 1
    return by_strength, gaps


def _measure_shift_toi(conn: sqlite3.Connection, game_id: int, into: _Season) -> bool:
    """Add the shift time differences of one game.

    Return False when the game gives no measure: it has no inputs, or the stored rows of the
    game cannot be read. A refused game counts under a stable key, so the count of refusals
    stays readable.
    """
    try:
        inputs = game_inputs(conn, game_id)
        if inputs is None:
            return False
        skaters = skater_times(conn, inputs)
    except StoreError:
        into.shift_toi_refused[_STORE_REFUSED] += 1
        return False
    if isinstance(skaters, CheckResult):
        into.shift_toi_refused[_reason(skaters, _SUMMARY_REFUSED)] += 1
    else:
        into.shift_toi.extend(abs(s.shift_seconds - s.boxscore_seconds) for s in skaters)
    return True


def _measure_strength(conn: sqlite3.Connection, game_id: int, into: _Season) -> None:
    """Add the strength time and shift count differences of one game with an ESPN summary."""
    try:
        built = build_game_stints(conn, game_id)
        if built is None:
            return
        pairs = strength_pairs(conn, built)
    except StoreError:
        into.espn_refused[_STINT_REFUSED] += 1
        return
    if isinstance(pairs, CheckResult):
        if not pairs.passed:
            into.espn_refused[_reason(pairs, _SUMMARY_REFUSED)] += 1
        return
    by_strength, gaps = strength_differences(pairs.espn, pairs.stints)
    for strength, values in by_strength.items():
        into.strength[strength].extend(values)
    into.shift_count.update(gaps)
    into.espn_games += 1
    into.espn_unjoined += len(pairs.unjoined)


def _games(conn: sqlite3.Connection) -> list[tuple[int, int, str]]:
    """Return the season, the game id, and the status of each final game.

    A final game with no status row has the status ``unread``.
    """
    return conn.execute(
        "SELECT g.season, g.game_id, COALESCE(s.status, ?)"
        " FROM latest_final_games g LEFT JOIN latest_event_status s ON s.game_id = g.game_id"
        " ORDER BY g.season, g.game_id",
        (UNREAD,),
    ).fetchall()


def _season_json(season: _Season) -> dict[str, Any]:
    return {
        "games": {name: season.games.get(name, 0) for name in (*STATUSES, UNREAD)},
        "measured_games": season.measured,
        "shift_toi": spread(season.shift_toi, TOI_TOLERANCE_S),
        "shift_toi_refused": dict(season.shift_toi_refused),
        "strength_toi": {
            strength: spread(values, STRENGTH_TOI_TOLERANCE_S)
            for strength, values in season.strength.items()
        },
        "shift_count": {
            "rows": sum(season.shift_count.values()),
            "stints_minus_espn": {str(gap): n for gap, n in sorted(season.shift_count.items())},
            "over": sum(
                n for gap, n in season.shift_count.items() if abs(gap) > SHIFT_COUNT_TOLERANCE
            ),
        },
        "espn_games": season.espn_games,
        "espn_unjoined": season.espn_unjoined,
        "espn_refused": dict(season.espn_refused),
    }


def coverage(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the status counts and the measured differences of each season, and of all seasons.

    The report reads the stored status of each game and measures each difference again from the
    stored rows of the settled games. It writes nothing.
    """
    seasons: dict[int, _Season] = {}
    for season, game_id, status in _games(conn):
        found = seasons.setdefault(season, _Season())
        found.games[status] += 1
        if status not in SETTLED:
            continue
        if _measure_shift_toi(conn, game_id, found):
            found.measured += 1
            _measure_strength(conn, game_id, found)
    total = _Season()
    for found in seasons.values():
        total.add(found)
    return {
        "tolerances": {
            "toi_s": TOI_TOLERANCE_S,
            "strength_toi_s": STRENGTH_TOI_TOLERANCE_S,
            "shift_count": SHIFT_COUNT_TOLERANCE,
        },
        "seasons": {str(season): _season_json(found) for season, found in sorted(seasons.items())},
        "all": _season_json(total),
    }
