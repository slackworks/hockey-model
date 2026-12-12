"""Model report documents for the publish tests. Each one passes the model report schema."""

import json
from pathlib import Path
from typing import Any

from hockey_model.model_report import game_content_sha256, model_report_file

DAY = "2026-11-04"
TAG = f"model-reports-{DAY}"
GENERATED = "2026-11-04T20:20:13.000000+00:00"
LATER = "2026-11-04T21:20:13.000000+00:00"
# The write script reads the real clock, so a start is far in the past or far ahead.
AHEAD = "2999-01-01T23:00:00.000000+00:00"
PAST = "2000-01-01T23:00:00.000000+00:00"
SHA = "0123456789abcdef0123456789abcdef01234567"


def model_game(game_id: int = 2026020001, **fields: Any) -> dict[str, Any]:
    """Return one game entry with its ``content_sha256``. Pass a field to change it."""
    entry: dict[str, Any] = {
        "game_id": game_id,
        "season": 20262027,
        "game_type": 2,
        "away": "TOR",
        "home": "MTL",
        "start_utc": AHEAD,
        "state": "FUT",
        "skipped": None,
        "as_of": GENERATED,
        "made_after_start": False,
        "win": {
            "home": 0.42,
            "away": 0.58,
            "interval": {"home_low": 0.36, "home_high": 0.48, "away_low": 0.52, "away_high": 0.64},
        },
        "expected_goals": {"home": 3.0, "away": 2.5, "basis": "recent_form"},
        "inputs": {"elo_logit": -0.25, "features": {"rest": 1.0}},
        "goalies": {"home": [], "away": []},
        "missing": [],
        "degraded_inputs": [],
        "training": None,
    }
    entry.update(fields)
    entry["content_sha256"] = game_content_sha256(entry)
    return entry


def model_report(*games: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """Return a model report of ``games``. Pass a field to change it."""
    report: dict[str, Any] = {
        "schema_version": 1,
        "date": DAY,
        "generated_at": GENERATED,
        "level": 0.8,
        "models": {
            "win": {
                "version": "0123456789abcdef",
                "fit_sha256": "b" * 64,
                "code_sha": SHA,
                "artifact_id": None,
                "features": ["rest"],
            }
        },
        "credits": [],
        "limitations": [],
        "training_gaps": [],
        "score_day": {"read_at": GENERATED},
        "games": list(games),
    }
    report.update(fields)
    return report


def save_report(report: dict[str, Any], directory: Path) -> Path:
    """Write ``report`` under its own file name in ``directory``. Return the path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / model_report_file(report)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
