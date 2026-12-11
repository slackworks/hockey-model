"""The game fields that the daily report and the model report write in the same way."""

import re
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from hockey_model.game import GamePrediction, MissingInput, MissingKind, TrainingInfo
from hockey_model.sources.nhl import GameRow
from hockey_model.store.timestamps import iso_utc

# A stale-source note carries the age of the newest read, which grows with the clock and is not
# an input. A hash replaces the age with a fixed word.
_AGE = re.compile(r"[0-9]+ hours old")
# The line of a day with no game. A build that no score read of the day covered says so, because
# otherwise it reads as a day that really had no game (#473).
NO_GAMES_LINE = "No games start on this day."
NO_SCORE_DAY_LINE = (
    "No good read of the score day worked before this build, so a game of this day may be missing."
)


def model_report_line(day: date) -> str:
    """Return the daily report line that names the model report release of ``day`` (#453)."""
    return (
        f"Model report: the release `model-reports-{day.isoformat()}` holds the numbers of each "
        "game as JSON, and it takes changes until the last puck drop."
    )


def skipped_reason(row: GameRow) -> str:
    """Return why a report makes no prediction for ``row``, or an empty string."""
    # A postponed game has no puck drop yet.
    if row.state == "PPD":
        return f"game is postponed (state {row.state}); no prediction"
    return ""


def score_day_json(read_at: datetime | None) -> dict[str, Any] | None:
    """Return the ``score_day`` block of a report, or ``None`` when no good read covered it.

    A report with no game reads the same day in ``daily`` and in ``model-report``, so the block
    is one shape in both. The publish step of #453 refuses an empty build unless this block is
    present, which is why the block is written now and the step is not.
    """
    return None if read_at is None else {"read_at": iso_utc(read_at)}


def missing_json(missing: Sequence[MissingInput]) -> list[dict[str, Any]]:
    """Return the ``missing`` list of a game."""
    return [{"kind": m.kind.value, "team": m.team, "note": m.note} for m in missing]


def degraded_json(prediction: GamePrediction) -> list[dict[str, Any]]:
    """Return the ``degraded_inputs`` list of a game."""
    return [
        {"feature": d.feature, "kind": d.kind.value, "teams": list(d.teams)}
        for d in prediction.degraded_inputs
    ]


def training_json(training: TrainingInfo | None) -> dict[str, Any] | None:
    """Return the ``training`` object of a game."""
    if training is None:
        return None
    return {
        "fit_id": training.fit_id,
        "fit_through_season": training.fit_through_season,
        "membership": training.membership.value,
    }


def without_age(missing: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return ``missing`` entries with the age of each stale-source note removed, for a hash."""
    return [
        {**m, "note": _AGE.sub("aged", m["note"])} if m["kind"] == MissingKind.STALE_SOURCE else m
        for m in missing
    ]
