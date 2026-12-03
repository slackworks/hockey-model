"""Which saved fits need a rebuild, and which forecasts an older fit made (#36)."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from hockey_model.forecast.replay import read_forecast
from hockey_model.game_model.basis import running_basis
from hockey_model.game_model.features import FEATURES
from hockey_model.game_model.seasons import FIT_FIRST
from hockey_model.store.db import StoreError
from hockey_model.store.fit_identity import artifact_id_of
from hockey_model.store.fits import LIVE_LABEL, artifact_from_row, fit_row, labels_of
from hockey_model.store.provenance import training_inputs
from hockey_model.store.timestamps import parse_iso_utc
from hockey_model.types import HockeyModelError

_REBUILD = frozenset({"stale", "incompatible", "invalid"})


def _incompatibility(features: str, provenance: dict[str, Any]) -> str | None:
    """Return why this code cannot use the fit, or None."""
    names = json.loads(features)
    unknown = [name for name in names if name not in FEATURES]
    if unknown:
        return f"this version has no feature {unknown[0]!r}"
    if provenance["basis"] != running_basis(names):
        return "the feature basis of the fit differs from the basis of this code"
    return None


def _newer_games(conn: sqlite3.Connection, cutoff: str) -> int:
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM latest_final_games WHERE season >= ? AND start_utc > ?",
        (FIT_FIRST, cutoff),
    ).fetchone()
    return count


def _compare_inputs(conn: sqlite3.Connection, saved: dict[str, Any]) -> dict[str, Any]:
    """Compare the training inputs of one saved fit with the store."""
    cutoff = saved["trained_through"]
    now = training_inputs(
        conn, saved["through_season"], None if cutoff is None else parse_iso_utc(cutoff)
    )
    changed = sorted(
        table for table, digest in saved["inputs"].items() if now["inputs"].get(table) != digest
    )
    return {
        "status": "stale" if changed else "current",
        "changed_inputs": changed,
        "newer_games": None if cutoff is None else _newer_games(conn, cutoff),
    }


def _judge(conn: sqlite3.Connection, fit_id: int) -> dict[str, Any]:
    """Return the status of one fit, with its artifact id and the reason for a bad one."""
    row = fit_row(conn, fit_id)
    saved_id = None
    try:
        stored = json.loads(row[2])
        saved_id = stored.get("artifact_id")
        provenance = stored.get("provenance")
        # A changed record is invalid, whatever basis it now claims.
        intact = (
            provenance is not None
            and artifact_id_of(json.loads(row[1]), row[0], stored) == saved_id
        )
        why = _incompatibility(row[1], provenance) if intact else None
        if why is not None:
            return {"status": "incompatible", "reason": why, "artifact_id": saved_id}
        artifact = artifact_from_row(fit_id, row)
    except (StoreError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"status": "invalid", "reason": str(exc), "artifact_id": saved_id}
    if artifact.provenance is None:
        return {"status": "legacy", "reason": "the fit was saved with no provenance"}
    return {
        **_compare_inputs(conn, artifact.provenance["training"]),
        "artifact_id": artifact.artifact_id,
    }


def _fit_status(conn: sqlite3.Connection, fit_id: int, labels: list[str]) -> dict[str, Any]:
    found = _judge(conn, fit_id)
    return {
        "fit_id": fit_id,
        "labels": labels,
        "artifact_id": found.get("artifact_id"),
        "status": found["status"],
        "needs_rebuild": found["status"] in _REBUILD,
        "changed_inputs": found.get("changed_inputs", []),
        "newer_games": found.get("newer_games"),
        "reason": found.get("reason"),
    }


def _live_record(conn: sqlite3.Connection) -> tuple[str, str] | None:
    """Return the features and weights of the live fit, or None when no fit is live.

    The row is read with no check, so a live fit that this code cannot use still compares.
    """
    row = conn.execute(
        "SELECT fit_id FROM fit_labels WHERE label = ? ORDER BY rowid DESC LIMIT 1", (LIVE_LABEL,)
    ).fetchone()
    if row is None:
        return None
    saved = fit_row(conn, row[0])
    return saved[1], saved[2]


def _forecast_entry(path: Path, live: tuple[str, str] | None) -> dict[str, Any]:
    """Return one forecast file, or the reason why it cannot be read."""
    entry: dict[str, Any] = {
        "file": str(path),
        "mode": None,
        "date": None,
        "fit_id": None,
        "artifact_id": None,
        "uses_live_fit": None,
        "error": None,
    }
    try:
        document = read_forecast(path)
    except HockeyModelError as exc:
        return {**entry, "error": str(exc)}
    fit = document["fit"]
    return {
        **entry,
        "mode": document["mode"],
        "date": document["date"],
        "fit_id": fit["fit_id"],
        "artifact_id": fit["artifact_id"],
        "uses_live_fit": None if live is None else (fit["features"], fit["weights"]) == live,
    }


def _forecasts(conn: sqlite3.Connection, directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        raise HockeyModelError(
            f"artifacts: {directory} is not a directory; "
            "pass the --out-dir of `hockey-model forecast`"
        )
    paths = sorted(directory.glob("*/forecast-*.json"))
    if not paths:
        raise HockeyModelError(
            f"artifacts: no forecast file below {directory}/MODE/; "
            "pass the --out-dir of `hockey-model forecast`, not a mode directory"
        )
    live = _live_record(conn)
    return [_forecast_entry(path, live) for path in paths]


def artifact_status(conn: sqlite3.Connection, forecast_dir: Path | None) -> dict[str, Any]:
    """Return the status of each saved fit, and of each forecast below ``forecast_dir``."""
    ids = [fit_id for (fit_id,) in conn.execute("SELECT fit_id FROM model_fits ORDER BY fit_id")]
    return {
        "fits": [_fit_status(conn, fit_id, list(labels_of(conn, fit_id))) for fit_id in ids],
        "forecasts": [] if forecast_dir is None else _forecasts(conn, forecast_dir),
    }
