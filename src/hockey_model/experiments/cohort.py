"""The cohort a confirmation run scores: its plan, its cutoff instant, and its size checks.

Design: docs/design/promotion-bar.md
"""

import sqlite3
from dataclasses import replace
from datetime import datetime

from hockey_model.experiments.looks import promotion_tail
from hockey_model.experiments.models import ExperimentRecord
from hockey_model.experiments.spend import cutoff_instant
from hockey_model.game_day import game_day_of
from hockey_model.game_model.seasons import SeasonPlan, confirmation_plan, in_cohort, season_of
from hockey_model.store.reads import LATEST_GAME, final_games_before
from hockey_model.types import HockeyModelError


def plan_for(record: ExperimentRecord, spent_after: datetime | None = None) -> SeasonPlan:
    """Return the plan of a confirmation record, with the interval tail of its look.

    ``spent_after`` is the latest cutoff of another registered record, when one exists. The
    cohort then starts after that instant, so the look reads no game that a consumer look or an
    earlier look already reads.
    """
    own = cutoff_instant(record)
    plan = confirmation_plan(max(own, spent_after or own))
    return replace(plan, interval_tail=promotion_tail(_look_of(record)))


def _look_of(record: ExperimentRecord) -> int:
    """Return the look number of a confirmation record, which the kind check has filled in."""
    if record.look_number is None:
        raise HockeyModelError(
            f"experiment {record.id!r}: a confirmation record needs a look_number"
        )
    return record.look_number


def minimum_games(record: ExperimentRecord) -> int:
    """Return the game floor that a confirmation record registered."""
    if record.min_games is None:
        raise HockeyModelError(
            f"experiment {record.id!r}: a confirmation record needs a min_games; register the "
            "smallest cohort that can decide the hypothesis"
        )
    return record.min_games


def require_spent_games(
    conn: sqlite3.Connection, record: ExperimentRecord, spent_after: datetime | None
) -> None:
    """Refuse a look that would score a game which another registered record already reads.

    The record's own cutoff sets the first game of its cohort, and ``spent_after`` sets the
    first game that no other record reads. A game between the two is one this look would score
    and another record already read, so it refuses. The check runs before any file is written,
    so a refused look stays unspent. The games come from the store, so a record registered after
    the games finished still meets this rule.
    """
    if spent_after is None:
        return
    own = cutoff_instant(record)
    if spent_after <= own:
        return
    reused = [
        game.start
        for game in final_games_before(conn, LATEST_GAME)
        if in_cohort(game, confirmation_plan(own)) and game.start <= spent_after
    ]
    if not reused:
        return
    first = min(reused)
    raise HockeyModelError(
        f"experiment {record.id!r}: {len(reused)} games of its cohort start at or before "
        f"{spent_after.isoformat()}, and another registered record already reads them; set "
        f"data_cutoff to a day whose games start after {first.date().isoformat()}"
    )


def floor_notes(record: ExperimentRecord, plan: SeasonPlan) -> list[str]:
    """Say so when another record's cutoff moved the start of the scored cohort.

    The note names both causes, because either one alone can move the start: the season floor
    puts the cohort at a later season, and another spending record's cutoff pushes it later by
    whole days within the same season.
    """
    notes: list[str] = []
    own = cutoff_instant(record)
    cutoff = plan.cutoff
    natural = season_of(game_day_of(cutoff)) if cutoff is not None else plan.scored[0]
    if natural != plan.scored[0]:
        notes.append(
            f"data_cutoff {record.data_cutoff} falls in season {natural}, before the confirmation "
            f"start; the cohort begins at season {plan.scored[0]}."
        )
    if cutoff is not None and cutoff > own:
        notes.append(
            f"another spending record already reads the games through "
            f"{cutoff.date().isoformat()}, so the cohort starts after that instant and not after "
            f"data_cutoff {record.data_cutoff}."
        )
    return notes


def require_cohort_size(
    conn: sqlite3.Connection, record: ExperimentRecord, plan: SeasonPlan
) -> int:
    """Return the cohort size, and refuse a confirmation run before it reaches ``min_games``."""
    games = [g for g in final_games_before(conn, LATEST_GAME) if in_cohort(g, plan)]
    minimum = minimum_games(record)
    if len(games) < minimum:
        raise HockeyModelError(
            f"experiment {record.id!r}: the confirmation cohort has {len(games)} games, "
            f"below the registered minimum of {minimum}; run "
            "`hockey-model refresh` and try again after more cohort games finish"
        )
    return len(games)


def require_scored_cohort(record: ExperimentRecord, scored: int, cohort: int) -> None:
    """Refuse a run that scored a different count of games than the cohort held before it.

    A game dropped during the run, for example for a missing feature, would otherwise record
    a smaller cohort than the one the pre-run check counted against ``min_games``.
    """
    if scored != cohort:
        raise HockeyModelError(
            f"experiment {record.id!r}: the run scored {scored} games, but the cohort held "
            f"{cohort} games before the run; the record is unchanged. "
            "Find why the run dropped games, then run again"
        )
