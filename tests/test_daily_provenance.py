"""The daily report and the consumer name the artifact behind a prediction (#36)."""

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

from forecast_support import DAY, NOW, seed_forecast
from provenance_support import FIT, THROUGH
from seeding import utc

from hockey_model import cli
from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.consumer import open_store
from hockey_model.daily_report import (
    DailyReport,
    build_report,
    inputs_sha256,
    model_identity,
    report_json,
    report_markdown,
)
from hockey_model.game_model.nhl_model import NhlGameModel
from hockey_model.report_schema import check_report
from hockey_model.store.db import connect
from hockey_model.store.fits import FitArtifact, FitRecord, FitRef, load_fit, save_fit


def _report(conn: sqlite3.Connection, artifact: FitArtifact) -> DailyReport:
    report = build_report(conn, NhlGameModel(conn, artifact), DAY, now=NOW)
    return replace(report, model=model_identity(artifact.fit, "abc123", artifact))


def test_the_report_carries_the_provenance_of_its_fit(store: sqlite3.Connection) -> None:
    seed_forecast(store)
    artifact = load_fit(store, FitRef(label="live"))
    report = _report(store, artifact)
    data = json.loads(json.dumps(report_json(report)))

    check_report(data)
    assert data["model"]["artifact_id"] == artifact.artifact_id
    provenance = data["model"]["provenance"]
    assert provenance["through_season"] == THROUGH
    assert provenance["game_count"] == 3
    assert provenance["code_revision"] == "abc123"
    assert len(provenance["inputs_sha256"]) == len(provenance["sources_sha256"]) == 64
    assert data["limitations"] == [MONEYPUCK_LEAK_NOTE]
    text = report_markdown(report)
    assert artifact.artifact_id is not None
    assert f"artifact {artifact.artifact_id[:12]}" in text
    assert MONEYPUCK_LEAK_NOTE in text


def test_a_legacy_fit_is_named_as_such(store: sqlite3.Connection) -> None:
    seed_forecast(store)
    save_fit(store, FitRecord(FIT, THROUGH, utc("2026-01-14T00:00"), label="live"))
    report = _report(store, load_fit(store, FitRef(label="live")))
    data = report_json(report)

    check_report(data)
    assert (data["model"]["artifact_id"], data["model"]["provenance"]) == (None, None)
    assert "legacy fit with no provenance" in report_markdown(report)


def test_the_provenance_does_not_change_the_input_fingerprint(store: sqlite3.Connection) -> None:
    seed_forecast(store)
    artifact = load_fit(store, FitRef(label="live"))
    with_it = _report(store, artifact)
    without = replace(with_it, model=model_identity(artifact.fit, "abc123"))

    assert inputs_sha256(with_it) == inputs_sha256(without)


def test_the_daily_command_writes_the_artifact_id(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "store.db"
    conn = connect(path)
    seed_forecast(conn)
    artifact_id = load_fit(conn, FitRef(label="live")).artifact_id
    conn.commit()
    conn.close()
    monkeypatch.setenv("HOCKEY_MODEL_DB", str(path))

    assert cli.main(["daily", "--date", DAY.isoformat(), "--out-dir", str(tmp_path)]) == 0
    data = json.loads((tmp_path / f"report-{DAY.isoformat()}.json").read_text())
    assert data["model"]["artifact_id"] == artifact_id


def test_the_consumer_names_the_artifact(tmp_path: Path) -> None:
    path = tmp_path / "store.db"
    conn = connect(path)
    seed_forecast(conn)
    artifact_id = load_fit(conn, FitRef(label="live")).artifact_id
    conn.commit()
    conn.close()

    with open_store(path, fit=FitRef(label="live")) as consumer:
        assert consumer.fit.artifact_id == artifact_id
