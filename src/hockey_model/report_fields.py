"""The game fields that the daily report and the model report write in the same way."""

import re
from collections.abc import Sequence
from typing import Any

from hockey_model.game import GamePrediction, MissingInput, MissingKind, TrainingInfo
from hockey_model.sources.nhl import GameRow

# A stale-source note carries the age of the newest read, which grows with the clock and is not
# an input. A hash replaces the age with a fixed word.
_AGE = re.compile(r"[0-9]+ hours old")


def skipped_reason(row: GameRow) -> str:
    """Return why a report makes no prediction for ``row``, or an empty string."""
    # A postponed game has no puck drop yet.
    if row.state == "PPD":
        return f"game is postponed (state {row.state}); no prediction"
    return ""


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
