"""Predict the games of a forecast from one store, as the export and the replay both do (#36)."""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any

from hockey_model.game import game_win_probability
from hockey_model.game_model.nhl_model import NhlGameModel
from hockey_model.game_model.training import game_input
from hockey_model.store.fits import FitArtifact
from hockey_model.store.reads import game_row
from hockey_model.store.timestamps import iso_utc, parse_iso_utc
from hockey_model.types import HockeyModelError


def _time_text(value: object) -> str:
    if isinstance(value, datetime):
        return iso_utc(value)
    raise TypeError(f"a prediction holds a {type(value).__name__}, which has no JSON form")


def predict_games(
    conn: sqlite3.Connection,
    artifact: FitArtifact,
    games: Sequence[tuple[int, str]],
    level: float,
) -> list[dict[str, Any]]:
    """Return one entry for each ``(game_id, as_of)``, in the JSON form of a forecast file."""
    model = NhlGameModel(conn, artifact)
    entries: list[dict[str, Any]] = []
    for game_id, as_of in games:
        row = game_row(conn, game_id)
        if row is None:
            raise HockeyModelError(f"predict game {game_id}: the snapshot does not hold the game")
        prediction = game_win_probability(
            game_input(row), model, as_of=parse_iso_utc(as_of), level=level
        )
        entry = {
            "game_id": game_id,
            "home": row.home,
            "away": row.away,
            "start_utc": iso_utc(row.start),
            "as_of": as_of,
            "prediction": asdict(prediction),
        }
        entries.append(json.loads(json.dumps(entry, default=_time_text)))
    return entries
