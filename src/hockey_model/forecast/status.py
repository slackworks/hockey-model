"""Which saved fits need a rebuild, and which forecasts an older fit made (#36)."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from hockey_model.forecast.replay import read_forecast
from hockey_model.game_model.basis import feature_basis
from hockey_model.game_model.features import FEATURES
from hockey_model.game_model.seasons import FIT_FIRST
from hockey_model.store.db import StoreError
from hockey_model.store.fits import LIVE_LABEL, FitRef, artifact_from_row, fit_row, load_fit
from hockey_model.store.provenance import training_inputs
from hockey_model.store.timestamps import parse_iso_utc
from hockey_model.types import HockeyModelError

_REBUILD = frozenset({"stale", "incompatible", "invalid"})


def _labels(conn: sqlite3.Connection) -> dict[int, list[str]]:
    """Return the labels that serve each fit now."""
    rows = conn.execute(
        "SELECT f.fit_id, f.label FROM fit_labels f WHERE f.rowid ="
        " (SELECT MAX(g.rowid) FROM fit_labels g WHERE g.label = f.label) ORDER BY f.label"
    )
    found: dict[int, list[str]] = {}
    for fit_id, label in rows:
        found.setdefault(fit_id, []).append(label)
    return found


def _incompatibility(features: str, provenance: dict[str, Any]) -> str | None:
    """Return why this code cannot use the fit, or None."""
    names = json.loads(features)
    unknown = [name for name in names if name not in FEATURES]
    if unknown:
        return f"this version has no feature {unknown[0]!r}"
    if provenance["basis"] != json.loads(json.dumps(feature_basis(names))):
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
    stored: dict[str, Any] = {}
    try:
        stored = json.loads(row[2])
        provenance = stored.get("provenance")
        why = None if provenance is None else _incompatibility(row[1], provenance)
        if why is not None:
            return {"status": "incompatible", "reason": why, "artifact_id": stored["artifact_id"]}
        artifact = artifact_from_row(fit_id, row)
    except (StoreError, ValueError, KeyError, TypeError) as exc:
        return {"status": "invalid", "reason": str(exc), "artifact_id": stored.get("artifact_id")}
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
    """Return the features and weights of the live fit, or None when no fit is live."""
    if not conn.execute("SELECT 1 FROM fit_labels WHERE label = ?", (LIVE_LABEL,)).fetchone():
        return None
    row = fit_row(conn, load_fit(conn, FitRef(label=LIVE_LABEL)).fit_id)
    return row[1], row[2]


def _forecasts(conn: sqlite3.Connection, directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        raise HockeyModelError(
            f"artifacts: {directory} is not a directory; "
            "pass the --out-dir of `hockey-model forecast`"
        )
    live = _live_record(conn)
    found: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*/forecast-*.json")):
        document = read_forecast(path)
        fit = document["fit"]
        found.append(
            {
                "file": str(path),
                "mode": document["mode"],
                "date": document["date"],
                "fit_id": fit["fit_id"],
                "artifact_id": fit["artifact_id"],
                "uses_live_fit": (fit["features"], fit["weights"]) == live,
            }
        )
    return found


def artifact_status(conn: sqlite3.Connection, forecast_dir: Path | None) -> dict[str, Any]:
    """Return the status of each saved fit, and of each forecast below ``forecast_dir``."""
    labels = _labels(conn)
    ids = [fit_id for (fit_id,) in conn.execute("SELECT fit_id FROM model_fits ORDER BY fit_id")]
    return {
        "fits": [_fit_status(conn, fit_id, labels.get(fit_id, [])) for fit_id in ids],
        "forecasts": [] if forecast_dir is None else _forecasts(conn, forecast_dir),
    }
