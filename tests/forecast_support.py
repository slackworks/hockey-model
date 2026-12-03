"""A store that can export a forecast, and helpers that export and edit one (#36)."""

import json
import sqlite3
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from provenance_support import save_provenanced, seed_inputs
from seeding import FETCHED, add_injury, add_starter_read, utc

from hockey_model.forecast.export import ForecastRequest, export_forecast
from hockey_model.forecast.files import content_sha256
from hockey_model.store.fits import FitRef
from hockey_model.store.source_reads import record_read

DAY = date(2026, 1, 20)
NOW = utc("2026-01-20T12:00")
AS_OF = NOW


def seed_forecast(conn: sqlite3.Connection, read_at: datetime = FETCHED) -> None:
    """Store the inputs, a starter read, an injury, source reads, and a live fit."""
    seed_inputs(conn, read_at)
    add_starter_read(conn, 9, "TOR", "espn", "Joseph Woll", "likely", fetched_at="2026-01-20T10:00")
    add_injury(conn, "BOS", "Jeremy Swayman", "Out", "2026-01-20T09:00")
    record_read(conn, "nhl_scores", "https://example/2026-01-19", utc("2026-01-19T06:00"), "boom")
    record_read(conn, "espn_starters", "https://example/starters", utc("2026-01-18T06:00"))
    save_provenanced(conn)


def export(
    conn: sqlite3.Connection,
    out_dir: Path,
    *,
    mode: str = "archived",
    as_of: datetime | None = None,
    day: date = DAY,
) -> Path:
    """Export the live fit's forecast of ``day``, as if the run were at ``NOW``."""
    request = ForecastRequest(
        day=day, mode=mode, as_of=as_of, level=0.8, now=NOW, code_revision="abc123"
    )
    path, _ = export_forecast(conn, FitRef(label="live"), request, out_dir)
    return path


def rewrite(path: Path, change: Callable[[dict[str, Any]], object], *, reseal: bool) -> None:
    """Edit a forecast file. ``reseal`` gives the edited file a matching content hash."""
    document = json.loads(path.read_text())
    change(document)
    if reseal:
        document["content_sha256"] = content_sha256(document)
    path.write_text(json.dumps(document))
