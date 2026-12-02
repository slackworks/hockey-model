"""Write one forecast of a game day as a file that replays with no store (#36)."""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.forecast.files import bytes_sha256, canonical_bytes, content_sha256, write_once
from hockey_model.forecast.predict import predict_games
from hockey_model.forecast.snapshot import load_snapshot, take_snapshot
from hockey_model.forecast.strict import check_strict_evidence
from hockey_model.game_model.basis import feature_basis
from hockey_model.json_schema import packaged_schema, validate_json
from hockey_model.sources.nhl import GameRow
from hockey_model.store.fits import FitArtifact, FitRef, fit_row, load_fit
from hockey_model.store.reads import LATEST_GAME, games_on_day
from hockey_model.store.timestamps import iso_utc, parse_iso_utc
from hockey_model.types import HockeyModelError
from hockey_model.utc import require_utc

EXPORT_VERSION = 1
SCHEMA_FILE = "forecast.schema.json"
ARCHIVED = "archived"
STRICT = "strict"
RESTATEMENT = "restatement"
MODES = (ARCHIVED, STRICT, RESTATEMENT)


@dataclass(frozen=True, slots=True)
class ForecastRequest:
    """What to export. ``now`` is the time of the run. ``as_of`` is None for an archived run."""

    day: date
    mode: str
    as_of: datetime | None
    level: float
    now: datetime
    code_revision: str | None

    def __post_init__(self) -> None:
        require_utc(self.now, "forecast now")
        if self.mode not in MODES:
            raise HockeyModelError(f"forecast: unknown mode {self.mode!r}; use {', '.join(MODES)}")
        if self.mode == ARCHIVED and self.as_of is not None:
            raise HockeyModelError(
                "forecast: an archived forecast is made as of now, so it takes no as_of"
            )
        if self.mode != ARCHIVED and self.as_of is None:
            raise HockeyModelError(f"forecast: mode {self.mode} needs as_of; pass a past time")
        if self.as_of is not None:
            require_utc(self.as_of, "forecast as_of")
            if self.as_of > self.now:
                raise HockeyModelError(
                    f"forecast: as_of {iso_utc(self.as_of)} is in the future; "
                    "pass a past time, or use mode archived"
                )


def _left_out_reason(game: GameRow, request: ForecastRequest) -> str | None:
    if game.state == "PPD":
        return "the game is postponed"
    if request.mode == ARCHIVED and game.start <= request.now:
        return "the game started before the export, so no forecast of it was issued"
    return None


def _games_of_day(
    conn: sqlite3.Connection, request: ForecastRequest, artifact: FitArtifact
) -> list[GameRow]:
    """Return the games of the day as the mode knows them."""
    games = games_on_day(conn, request.day)
    if request.mode != STRICT or request.as_of is None:
        return games
    check_strict_evidence(conn, artifact, games, request.as_of)
    # The rows of as_of decide the state and the start of each game.
    held = load_snapshot(take_snapshot(conn, [], [], request.as_of))
    try:
        return games_on_day(held, request.day)
    finally:
        held.close()


def _fit_entry(conn: sqlite3.Connection, artifact: FitArtifact) -> dict[str, Any]:
    through, features, weights, created_at = fit_row(conn, artifact.fit_id)
    return {
        "fit_id": artifact.fit_id,
        "labels": list(artifact.labels),
        "artifact_id": artifact.artifact_id,
        "provenance_status": "legacy" if artifact.artifact_id is None else "recorded",
        "fit_through_season": through,
        "features": features,
        "weights": weights,
        "created_at": iso_utc(parse_iso_utc(created_at)),
    }


def _predictions(
    tables: dict[str, Any], artifact: FitArtifact, games: Sequence[tuple[int, str]], level: float
) -> list[dict[str, Any]]:
    # The export predicts from the snapshot, so the file holds what a replay of it computes.
    memory = load_snapshot(tables)
    try:
        return predict_games(memory, artifact, games, level)
    finally:
        memory.close()


def export_forecast(
    conn: sqlite3.Connection, ref: FitRef, request: ForecastRequest, out_dir: Path
) -> Path:
    """Write the forecast of ``request`` below ``out_dir`` and return the forecast file."""
    artifact = load_fit(conn, ref)
    as_of = request.as_of or request.now
    games = _games_of_day(conn, request, artifact)
    reasons = {game.game_id: _left_out_reason(game, request) for game in games}
    kept = [(g.game_id, min(as_of, g.start)) for g in games if reasons[g.game_id] is None]
    bound = as_of if request.mode == STRICT else LATEST_GAME
    tables = take_snapshot(conn, [g for g, _ in kept], [cutoff for _, cutoff in kept], bound)
    snapshot = canonical_bytes(tables)
    snapshot_name = f"snapshot-{bytes_sha256(snapshot)}.json"
    document: dict[str, Any] = {
        "export_version": EXPORT_VERSION,
        "mode": request.mode,
        "date": request.day.isoformat(),
        "as_of": iso_utc(as_of),
        "created_at": iso_utc(request.now),
        "level": request.level,
        "package_version": version("hockey-model"),
        "code_revision": request.code_revision,
        "fit": _fit_entry(conn, artifact),
        "basis": feature_basis(artifact.fit.features),
        "snapshot": {"file": snapshot_name, "sha256": bytes_sha256(snapshot)},
        "games": _predictions(
            tables, artifact, [(g, iso_utc(at)) for g, at in kept], request.level
        ),
        "left_out": [{"game_id": g, "reason": why} for g, why in reasons.items() if why],
        "limitations": [MONEYPUCK_LEAK_NOTE],
    }
    document["content_sha256"] = content_sha256(document)
    validate_json(document, packaged_schema(SCHEMA_FILE), SCHEMA_FILE)
    folder = out_dir / request.mode
    # The snapshot goes first, so no forecast file names a snapshot that is not there.
    write_once(folder / snapshot_name, snapshot)
    path = folder / f"forecast-{document['content_sha256']}.json"
    write_once(path, canonical_bytes(document))
    return path
