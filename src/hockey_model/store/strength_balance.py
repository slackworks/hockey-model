"""Compare the penalties of reconciled games with those of incomplete games (#41).

The strength rates read reconciled games only. A game with more penalties changes strength more
often, so it can fail reconciliation more often. The comparison reads the play-by-play alone,
because the shift chart is what a failed check doubts. The reader makes no write.
Design: docs/design/strength-rates.md
"""

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean, variance
from typing import Any

STATUSES = ("reconciled", "incomplete")


@dataclass(frozen=True, slots=True)
class GameBalance:
    """The penalties of one game, and the share of its events with unequal skaters."""

    season: int
    status: str
    penalties: int
    advantage_share: float


# A situation code is the away goalie, the away skaters, the home skaters, and the home goalie.
# An event is uneven when both goalies are in and the skater counts differ.
_EVENTS = """
SELECT
    game_id,
    SUM(type = 'penalty'),
    SUM(
        substr(situation_code, 1, 1) = '1'
        AND substr(situation_code, 4, 1) = '1'
        AND substr(situation_code, 2, 1) != substr(situation_code, 3, 1)
    ),
    COUNT(situation_code)
FROM pbp_events
WHERE obs_id IN (SELECT obs_id FROM latest_event_observations) AND period_type != 'SO'
GROUP BY game_id
"""


def game_balances(conn: sqlite3.Connection) -> list[GameBalance]:
    """Return the balance of each final game that is reconciled or incomplete."""
    status = dict(conn.execute("SELECT game_id, status FROM latest_event_status"))
    season = dict(conn.execute("SELECT game_id, season FROM latest_final_games"))
    return [
        GameBalance(season[game_id], status[game_id], penalties, (uneven or 0) / coded)
        for game_id, penalties, uneven, coded in conn.execute(_EVENTS)
        if status.get(game_id) in STATUSES and game_id in season and coded
    ]


def _group(games: Sequence[GameBalance]) -> dict[str, Any] | None:
    if not games:
        return None
    return {
        "games": len(games),
        "penalties": fmean(g.penalties for g in games),
        "advantage_share": fmean(g.advantage_share for g in games),
    }


def _compare(games: Sequence[GameBalance]) -> dict[str, Any]:
    """Return both groups, and the penalty difference with its standard error."""
    split = {status: [g.penalties for g in games if g.status == status] for status in STATUSES}
    reconciled, incomplete = split.values()
    enough = len(reconciled) > 1 and len(incomplete) > 1
    error = None
    if enough:
        error = math.sqrt(
            variance(reconciled) / len(reconciled) + variance(incomplete) / len(incomplete)
        )
    return {
        **{status: _group([g for g in games if g.status == status]) for status in STATUSES},
        "penalty_difference": fmean(reconciled) - fmean(incomplete) if enough else None,
        "penalty_difference_se": error,
    }


def balance_summary(games: Sequence[GameBalance], last_season: int) -> dict[str, Any]:
    """Return the comparison of each season through ``last_season``, and of all of them."""
    kept = [g for g in games if g.season <= last_season]
    return {
        "pooled": _compare(kept),
        "seasons": {
            str(season): _compare([g for g in kept if g.season == season])
            for season in sorted({g.season for g in kept})
        },
    }
