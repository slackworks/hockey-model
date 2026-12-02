"""Run a forecast file again from the file and its snapshot, with no store (#36)."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hockey_model.forecast.export import EXPORT_VERSION, SCHEMA_FILE
from hockey_model.forecast.files import bytes_sha256, content_sha256
from hockey_model.forecast.predict import predict_games
from hockey_model.forecast.snapshot import load_snapshot
from hockey_model.game_model.basis import feature_basis
from hockey_model.json_schema import packaged_schema, read_json_object, validate_json
from hockey_model.store.fits import FitArtifact, artifact_from_row
from hockey_model.types import HockeyModelError

_SNAPSHOT_NAME = re.compile(r"snapshot-[0-9a-f]{64}\.json")


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Whether the replay gave the saved predictions. ``mismatched`` names each game that did
    not.
    """

    forecast: str
    mode: str
    artifact_id: str | None
    games: int
    match: bool
    mismatched: tuple[int, ...]


def _fail(path: Path, why: str) -> HockeyModelError:
    return HockeyModelError(f"replay {path}: {why}")


def read_forecast(path: Path) -> dict[str, Any]:
    """Return the checked forecast document of ``path``. A changed file raises."""
    document = read_json_object(path, "replay", "forecast file")
    found = document.get("export_version")
    if found != EXPORT_VERSION:
        raise _fail(
            path,
            f"export_version is {found!r}, and this code reads {EXPORT_VERSION}; "
            "use the hockey-model version that wrote the file",
        )
    validate_json(document, packaged_schema(SCHEMA_FILE), SCHEMA_FILE)
    if document["content_sha256"] != content_sha256(document):
        raise _fail(path, "the file does not match its content_sha256, so it was changed")
    return document


def _artifact(path: Path, document: dict[str, Any]) -> FitArtifact:
    """Return the fit that the file holds, after the identity and basis checks."""
    fit = document["fit"]
    row = (fit["fit_through_season"], fit["features"], fit["weights"], fit["created_at"])
    artifact = artifact_from_row(fit["fit_id"], row, tuple(fit["labels"]))
    if artifact.artifact_id != fit["artifact_id"]:
        raise _fail(path, "the artifact_id of the file is not the artifact_id of its fit")
    # A legacy fit holds no basis of its own, so the basis of the export is the check for it.
    running = json.loads(json.dumps(feature_basis(artifact.fit.features)))
    if document["basis"] != running:
        raise _fail(
            path,
            "the feature basis of the forecast differs from the basis of this code; "
            "use the code revision that wrote the file",
        )
    return artifact


def _snapshot(path: Path, document: dict[str, Any]) -> dict[str, Any]:
    name = document["snapshot"]["file"]
    if not _SNAPSHOT_NAME.fullmatch(name):
        raise _fail(path, f"{name!r} is not the name of a snapshot file")
    try:
        data = (path.parent / name).read_bytes()
    except OSError as exc:
        raise _fail(
            path, f"cannot read the snapshot {name}: {exc}; put it beside the file"
        ) from exc
    if bytes_sha256(data) != document["snapshot"]["sha256"]:
        raise _fail(path, f"the hash of the snapshot {name} differs, so it was changed")
    return json.loads(data)


def replay_forecast(path: Path) -> ReplayResult:
    """Predict the games of ``path`` again and compare every value with the saved one."""
    document = read_forecast(path)
    artifact = _artifact(path, document)
    saved = document["games"]
    memory = load_snapshot(_snapshot(path, document))
    try:
        games = [(entry["game_id"], entry["as_of"]) for entry in saved]
        again = predict_games(memory, artifact, games, document["level"])
    finally:
        memory.close()
    mismatched = tuple(old["game_id"] for old, new in zip(saved, again, strict=True) if old != new)
    return ReplayResult(
        str(path), document["mode"], artifact.artifact_id, len(saved), not mismatched, mismatched
    )
