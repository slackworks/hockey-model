"""Run a forecast file again from the file and its snapshot, with no store (#36)."""

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hockey_model.forecast.export import EXPORT_VERSION, SCHEMA_FILE
from hockey_model.forecast.files import content_sha256
from hockey_model.forecast.predict import predict_games
from hockey_model.forecast.snapshot import load_snapshot
from hockey_model.game_model.basis import running_basis
from hockey_model.json_schema import packaged_schema, read_json_object, validate_json
from hockey_model.store.db import StoreError
from hockey_model.store.fit_identity import artifact_id_of
from hockey_model.store.fits import FitArtifact, artifact_from_row
from hockey_model.types import HockeyModelError

_SNAPSHOT_NAME = re.compile(r"snapshot-[0-9a-f]{64}\.json")
# What a file with a matching hash and a wrong content can raise from the code that reads it.
_BAD_CONTENT = (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error)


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
    return HockeyModelError(f"forecast file {path}: {why}")


def _check_fit_entry(path: Path, fit: dict[str, Any]) -> None:
    """Raise unless the artifact_id of the fit entry is the id of the fit that it holds."""
    try:
        weights = json.loads(fit["weights"])
        saved = weights.get("artifact_id")
        features = json.loads(fit["features"])
        computed = (
            None if saved is None else artifact_id_of(features, fit["fit_through_season"], weights)
        )
    except _BAD_CONTENT as exc:
        raise _fail(path, f"the artifact_id of the fit cannot be checked ({exc})") from exc
    status = "legacy" if saved is None else "recorded"
    if not fit["artifact_id"] == saved == computed or fit["provenance_status"] != status:
        raise _fail(path, "the artifact_id or its status does not match the fit that it holds")


def read_forecast(path: Path) -> dict[str, Any]:
    """Return the forecast document of ``path`` after the version, schema, and hash checks."""
    document = read_json_object(path, "forecast file", "forecast file")
    found = document.get("export_version")
    if found != EXPORT_VERSION:
        raise _fail(
            path,
            f"export_version is {found!r}, and this code reads {EXPORT_VERSION}; "
            "use the hockey-model version that wrote the file",
        )
    try:
        validate_json(document, packaged_schema(SCHEMA_FILE), SCHEMA_FILE)
    except HockeyModelError as exc:
        raise _fail(path, str(exc)) from exc
    if document["content_sha256"] != content_sha256(document):
        raise _fail(path, "the file does not match its content_sha256; get the file again")
    _check_fit_entry(path, document["fit"])
    return document


def _artifact(path: Path, document: dict[str, Any]) -> FitArtifact:
    """Return the fit that the file holds, when this code can compute what it computed."""
    fit = document["fit"]
    fix = (
        f"use hockey-model {document['package_version']} at code revision "
        f"{document['code_revision'] or 'unknown'}, which wrote the file"
    )
    row = (fit["fit_through_season"], fit["features"], fit["weights"], fit["created_at"])
    try:
        # A legacy fit holds no basis of its own, so the basis of the export is its check.
        if document["basis"] != running_basis(json.loads(fit["features"])):
            raise _fail(path, f"its feature basis differs from the basis of this code; {fix}")
        return artifact_from_row(fit["fit_id"], row, tuple(fit["labels"]))
    except (StoreError, *_BAD_CONTENT) as exc:
        raise _fail(path, f"this code cannot use its fit ({exc}); {fix}") from exc


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not a JSON number")


def _snapshot(path: Path, document: dict[str, Any]) -> sqlite3.Connection:
    """Return the snapshot of the file as a store in memory. The caller closes it."""
    name = document["snapshot"]["file"]
    if not _SNAPSHOT_NAME.fullmatch(name):
        raise _fail(path, f"{name!r} is not the name of a snapshot file")
    try:
        data = (path.parent / name).read_bytes()
    except OSError as exc:
        why = f"cannot read the snapshot {name}: {exc}; put it beside the file"
        raise _fail(path, why) from exc
    if hashlib.sha256(data).hexdigest() != document["snapshot"]["sha256"]:
        raise _fail(path, f"the hash of the snapshot {name} differs; get the snapshot again")
    try:
        return load_snapshot(json.loads(data, parse_constant=_refuse_constant))
    except _BAD_CONTENT as exc:
        raise _bad_snapshot(path, exc) from exc


def _bad_snapshot(path: Path, exc: Exception) -> HockeyModelError:
    return _fail(
        path,
        f"the snapshot does not fit this code ({type(exc).__name__}: {exc}); "
        "use the hockey-model version that wrote the file",
    )


def replay_forecast(path: Path) -> ReplayResult:
    """Predict the games of ``path`` again and compare every value with the saved one."""
    document = read_forecast(path)
    artifact = _artifact(path, document)
    saved = document["games"]
    memory = _snapshot(path, document)
    try:
        games = [(entry["game_id"], entry["as_of"]) for entry in saved]
        again = predict_games(memory, artifact, games, document["level"])
    except (HockeyModelError, *_BAD_CONTENT) as exc:
        raise _bad_snapshot(path, exc) from exc
    finally:
        memory.close()
    mismatched = tuple(old["game_id"] for old, new in zip(saved, again, strict=True) if old != new)
    return ReplayResult(
        str(path), document["mode"], artifact.artifact_id, len(saved), not mismatched, mismatched
    )
