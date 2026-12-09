"""Model report version 1: every model number of each game of one game day, as one JSON file.

The schema beside this module is the shape. ``docs/design/model-report.md`` gives the meaning
of each field, and the choices behind it.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.daily_report import identity_json, model_identity
from hockey_model.forecast.files import content_sha256, write_once
from hockey_model.game import (
    Game,
    GamePrediction,
    MissingKind,
    StarterSource,
    StarterStatus,
    checked_prediction,
    require_level,
)
from hockey_model.game_model.elo import ELO_INITIAL
from hockey_model.game_model.goalies import reported_since, withdrawn_note
from hockey_model.game_model.nhl_model import (
    LEAGUE_DEFAULT_NOTE,
    ModelRun,
    NhlGameModel,
)
from hockey_model.game_model.training import game_input
from hockey_model.identity import Catalog
from hockey_model.json_schema import packaged_schema, validate_json
from hockey_model.report_fields import (
    degraded_json,
    missing_json,
    score_day_json,
    skipped_reason,
    training_json,
    without_age,
)
from hockey_model.report_interval import interval_json
from hockey_model.sources.nhl import GameRow
from hockey_model.store.reads import games_on_day, player_catalog, score_day_read_at
from hockey_model.store.staleness import training_gaps
from hockey_model.store.timestamps import iso_utc
from hockey_model.utc import require_utc

MODEL_REPORT_SCHEMA_VERSION = 1
MODEL_REPORT_SCHEMA_FILE = "model_report.schema.json"
# The maxLength of a note in the schema. A note can quote a name from a remote feed.
NOTE_LIMIT = 500


class ReportNoteKind(StrEnum):
    """The ``missing`` kinds that only the model report has."""

    NO_NHL_ID = "no_nhl_id"
    LEAGUE_DEFAULT = "league_default"
    BLOCK_UNAVAILABLE = "block_unavailable"


@dataclass(frozen=True, slots=True)
class _Build:
    """What every game of one build shares."""

    model: NhlGameModel
    level: float
    catalog: Catalog


def _note(kind: ReportNoteKind, team: str | None, note: str) -> dict[str, Any]:
    return {"kind": kind.value, "team": team, "note": note}


def _goalie_side(
    build: _Build, game: Game, team: str, as_of: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the goalie list of one side, and its model report notes."""
    start = build.model.starter(game, team, as_of, build.catalog)
    if start is None:
        return [], []
    if start.player.nhl_id is None:
        text = f"{start.player.full_name} has no NHL id and is left out of goalies"
        return [], [_note(ReportNoteKind.NO_NHL_ID, team, text)]
    read_at = None
    if start.source is not StarterSource.MODEL_GUESS:
        # A confirmed start is already the first confirmed read.
        since = start.read_at
        if start.status is StarterStatus.LIKELY:
            since = reported_since(build.model.connection, game, team, start, build.catalog)
        read_at = iso_utc(since)
    entry = {
        "nhl_id": start.player.nhl_id,
        "name": start.player.full_name,
        "status": start.status.value,
        "source": start.source.value,
        "read_at": read_at,
        "start_probability": None,
        "team_win_if_starts": None,
    }
    conn = build.model.connection
    cutoff = (game.game_id, as_of)
    text = withdrawn_note(conn, team, start, build.catalog, cutoff)
    notes = (
        []
        if text is None
        else [{"kind": MissingKind.GOALIE_CONFLICT.value, "team": team, "note": text}]
    )
    return [entry], notes


def _marked_defaults(missing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each expected-goals note of a league average the ``league_default`` kind."""
    kind = ReportNoteKind.LEAGUE_DEFAULT.value
    return [{**m, "kind": kind} if m["note"] == LEAGUE_DEFAULT_NOTE else m for m in missing]


def _clipped(note: dict[str, Any]) -> dict[str, Any]:
    """Cut a long note, so one long feed value cannot fail the report of the day."""
    text = note["note"]
    if len(text) <= NOTE_LIMIT:
        return note
    return {**note, "note": text[: NOTE_LIMIT - 3] + "..."}


def _report_notes(run: ModelRun, prediction: GamePrediction) -> list[dict[str, Any]]:
    """Return the notes of a predicted game that the daily report does not have."""
    notes: list[dict[str, Any]] = []
    rating = f"inputs.elo_logit: no earlier game, so the rating {ELO_INITIAL:g} is used"
    notes.extend(_note(ReportNoteKind.LEAGUE_DEFAULT, t, rating) for t in run.unrated)
    if prediction.home_win_interval is None:
        reason = "win.interval: the fit has no coefficient uncertainty"
        notes.append(_note(ReportNoteKind.BLOCK_UNAVAILABLE, None, reason))
    return notes


def _inputs(model: NhlGameModel, run: ModelRun) -> dict[str, Any]:
    row = run.features
    # The row can hold a value that the fit does not read, such as rest in an Elo-only fit.
    names = model.artifact.fit.features
    return {"elo_logit": row.elo_logit, "features": {name: row.values[name] for name in names}}


def _predicted_blocks(
    build: _Build, row: GameRow, as_of: datetime
) -> tuple[dict[str, Any], GamePrediction]:
    game = game_input(row)
    run = build.model.run(game, as_of, build.level)
    prediction = checked_prediction(game, run.prediction, as_of, build.level)
    notes = [*_marked_defaults(missing_json(prediction.missing)), *_report_notes(run, prediction)]
    goalies: dict[str, list[dict[str, Any]]] = {}
    for side, team in (("home", game.home), ("away", game.away)):
        goalies[side], left_out = _goalie_side(build, game, team, as_of)
        notes.extend(left_out)
    blocks = {
        "made_after_start": prediction.made_after_start,
        "win": {
            "home": prediction.home_win,
            "away": prediction.away_win,
            "interval": interval_json(prediction),
        },
        "expected_goals": {
            "home": prediction.home_goals.point,
            "away": prediction.away_goals.point,
            "basis": "recent_form",
        },
        "inputs": _inputs(build.model, run),
        "goalies": goalies,
        "missing": [_clipped(n) for n in notes],
        "degraded_inputs": degraded_json(prediction),
        "training": training_json(prediction.training),
    }
    return blocks, prediction


def _skipped_blocks(made_after_start: bool) -> dict[str, Any]:
    return {
        "made_after_start": made_after_start,
        "win": None,
        "expected_goals": None,
        "inputs": None,
        "goalies": None,
        "missing": [],
        "degraded_inputs": [],
        "training": None,
    }


def game_content_sha256(entry: Mapping[str, Any]) -> str:
    """Return the ``content_sha256`` of a game entry: its hash without the times of a build.

    It leaves out ``content_sha256``, ``as_of``, each goalie ``read_at``, and the age in a
    stale-source note, so two builds with the same numbers give the same hash. It also leaves
    out ``state``, which is the state of the schedule and not a number of the forecast, so a
    game that moves from ``FUT`` to its pre-game state adds no build (#478).
    """
    hashed = {key: value for key, value in entry.items() if key not in ("as_of", "state")}
    hashed["missing"] = without_age(entry["missing"])
    if entry["goalies"] is not None:
        hashed["goalies"] = {
            side: [{k: v for k, v in goalie.items() if k != "read_at"} for goalie in found]
            for side, found in entry["goalies"].items()
        }
    return content_sha256(hashed)


def _win_model_json(model: NhlGameModel, code_sha: str | None) -> dict[str, Any]:
    found = identity_json(model_identity(model.artifact.fit, code_sha, model.artifact))
    # The model report names the fit by its artifact id and holds no provenance.
    return {key: value for key, value in found.items() if key != "provenance"}


def build_model_report(
    model: NhlGameModel,
    day: date,
    *,
    now: datetime,
    code_sha: str | None,
    level: float = 0.8,
) -> dict[str, Any]:
    """Return the model report of every game that starts on ``day``.

    A game that started before ``now`` takes the inputs known at its start. The first game that
    fails raises, so a report never lacks a game without a word.
    """
    require_utc(now, "model report now")
    require_level(level)
    conn = model.connection
    build = _Build(model, level, player_catalog(conn))
    games: list[dict[str, Any]] = []
    credits: set[str] = set()
    for row in games_on_day(conn, day):
        as_of = min(now, row.start)
        reason = skipped_reason(row)
        if reason:
            blocks = _skipped_blocks(now >= row.start)
        else:
            blocks, prediction = _predicted_blocks(build, row, as_of)
            credits.update(prediction.credits)
        entry = {
            "game_id": row.game_id,
            "season": row.season,
            "game_type": row.game_type,
            "away": row.away,
            "home": row.home,
            "start_utc": iso_utc(row.start),
            "state": row.state,
            "skipped": reason or None,
            "as_of": iso_utc(as_of),
            **blocks,
        }
        entry["content_sha256"] = game_content_sha256(entry)
        games.append(entry)
    return {
        "schema_version": MODEL_REPORT_SCHEMA_VERSION,
        "date": day.isoformat(),
        "generated_at": iso_utc(now.astimezone(UTC)),
        "level": level,
        "models": {"win": _win_model_json(model, code_sha or None)},
        "credits": sorted(credits),
        "limitations": [MONEYPUCK_LEAK_NOTE],
        "training_gaps": list(training_gaps(conn, now)),
        "score_day": score_day_json(score_day_read_at(conn, day, now)),
        "games": games,
    }


def check_model_report(report: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``report`` matches the model report schema."""
    schema = packaged_schema(MODEL_REPORT_SCHEMA_FILE)
    validate_json(report, schema, MODEL_REPORT_SCHEMA_FILE)


def model_report_file(report: Mapping[str, Any]) -> str:
    """Return the file name of one build: ``model-report-DATE-HHMMSSZ.json``.

    Both values are parsed, so the name cannot hold a path separator.
    """
    day = date.fromisoformat(report["date"])
    at = datetime.fromisoformat(report["generated_at"]).astimezone(UTC)
    return f"model-report-{day.isoformat()}-{at:%H%M%S}Z.json"


def write_model_report(report: Mapping[str, Any], out_dir: Path) -> Path:
    """Check ``report`` and write it to a new file in ``out_dir``. Return the path.

    A report that does not match the schema writes no file. A file of a build is never replaced.
    """
    check_model_report(report)
    path = out_dir / model_report_file(report)
    write_once(path, (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return path
