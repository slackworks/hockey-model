"""A frozen forecast replays to the same numbers, whatever the store holds later (#36)."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from forecast_support import AS_OF, DAY, export, rewrite, seed_forecast
from provenance_support import FIT, THROUGH, save_provenanced
from seeding import add_game, add_team_form, utc

from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.forecast import export as export_module
from hockey_model.forecast.replay import replay_forecast
from hockey_model.forecast.snapshot import SNAPSHOT_TABLES
from hockey_model.game import game_win_probability
from hockey_model.game_model.logistic import LogisticFit
from hockey_model.game_model.nhl_model import NhlGameModel
from hockey_model.game_model.training import game_input
from hockey_model.store.fits import FitRecord, FitRef, load_fit, save_fit
from hockey_model.store.reads import game_row
from hockey_model.types import HockeyModelError

LATER = utc("2027-01-01T00:00")


def _document(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def test_an_archived_forecast_replays_to_the_same_predictions(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    document = _document(path)

    assert path.parent == tmp_path / "archived"
    assert document["mode"] == "archived"
    assert [game["game_id"] for game in document["games"]] == [9]
    assert document["fit"]["artifact_id"] == load_fit(store, FitRef(label="live")).artifact_id
    assert document["fit"]["provenance_status"] == "recorded"
    assert document["limitations"] == [MONEYPUCK_LEAK_NOTE]
    result = replay_forecast(path)
    assert (result.match, result.games, result.mismatched) == (True, 1, ())


def test_the_export_matches_the_model_over_the_whole_store(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    model = NhlGameModel(store, load_fit(store, FitRef(label="live")))
    row = game_row(store, 9)
    assert row is not None
    live = game_win_probability(game_input(row), model, as_of=AS_OF, level=0.8)

    predicted = _document(path)["games"][0]["prediction"]
    assert predicted["home_win"] == live.home_win
    assert predicted["home_goals"]["point"] == live.home_goals.point
    assert [note["note"] for note in predicted["missing"]] == [m.note for m in live.missing]


def test_later_corrections_and_fits_do_not_change_a_frozen_forecast(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    frozen = path.read_bytes()
    add_game(store, 3, "2026-01-12T00:00", "TOR", "BOS", score=(0, 9), fetched_at=LATER)
    add_team_form(store, 3, "TOR", 0.1, 8.0, fetched_at=LATER)
    save_provenanced(store, LogisticFit(FIT.features, 2.0, 0.1, dict(FIT.weights)))

    assert replay_forecast(path).match
    assert path.read_bytes() == frozen


def test_a_restatement_is_a_new_record_beside_the_archived_one(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    archived = export(store, tmp_path)
    save_provenanced(store, LogisticFit(FIT.features, 2.0, 0.1, dict(FIT.weights)))
    restated = export(store, tmp_path, mode="restatement", as_of=AS_OF)

    assert restated.parent == tmp_path / "restatement"
    assert _document(restated)["mode"] == "restatement"
    old, new = _document(archived)["games"][0], _document(restated)["games"][0]
    assert old["prediction"]["home_win"] != new["prediction"]["home_win"]
    assert archived.exists()
    assert replay_forecast(archived).match


def test_the_same_export_twice_keeps_the_first_file(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    first = export(store, tmp_path)
    stamp = first.stat().st_mtime_ns

    assert export(store, tmp_path) == first
    assert first.stat().st_mtime_ns == stamp


def test_a_started_game_is_left_out_of_an_archived_forecast(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    add_game(store, 8, "2026-01-20T11:00", "NYR", "MTL", state="LIVE")
    add_game(store, 7, "2026-01-20T23:30", "VAN", "CGY", state="PPD")
    document = _document(export(store, tmp_path))

    assert [game["game_id"] for game in document["games"]] == [9]
    assert {entry["game_id"] for entry in document["left_out"]} == {7, 8}


def test_a_legacy_fit_is_labelled(store: sqlite3.Connection, tmp_path: Path) -> None:
    seed_forecast(store)
    save_fit(store, FitRecord(FIT, THROUGH, utc("2026-01-13T00:00"), label="live"))
    path = export(store, tmp_path)

    fit = _document(path)["fit"]
    assert (fit["provenance_status"], fit["artifact_id"]) == ("legacy", None)
    assert replay_forecast(path).match


def test_the_snapshot_holds_every_table_that_a_prediction_reads(
    store: sqlite3.Connection,
) -> None:
    seed_forecast(store)
    model = NhlGameModel(store, load_fit(store, FitRef(label="live")))
    row = game_row(store, 9)
    assert row is not None
    read: set[str] = set()
    views = {name for (name,) in store.execute("SELECT name FROM sqlite_master WHERE type='view'")}

    def record(action: int, table: str | None, *_: object) -> int:
        if action == sqlite3.SQLITE_READ and table:
            read.add(table)
        return sqlite3.SQLITE_OK

    store.set_authorizer(record)
    game_win_probability(game_input(row), model, as_of=AS_OF, level=0.8)
    store.set_authorizer(None)

    assert read - views <= set(SNAPSHOT_TABLES)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["games"][0]["prediction"].__setitem__("home_win", 0.5), "content_sha256"),
        (lambda d: d.__setitem__("export_version", 99), "export_version"),
        (lambda d: d["snapshot"].__setitem__("sha256", "0" * 64), "content_sha256"),
    ],
    ids=["prediction", "version", "snapshot-hash"],
)
def test_an_altered_forecast_is_refused(
    store: sqlite3.Connection, tmp_path: Path, change: Any, message: str
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    rewrite(path, change, reseal=False)

    with pytest.raises(HockeyModelError, match=message):
        replay_forecast(path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["fit"].__setitem__(
                "weights", d["fit"]["weights"].replace('"intercept": 0.1', '"intercept": 0.2')
            ),
            "artifact_id",
        ),
        (lambda d: d["basis"].__setitem__("starter_window", 11), "basis"),
        (lambda d: d["snapshot"].__setitem__("file", "../snapshot-x.json"), "snapshot"),
    ],
    ids=["fit-weights", "basis", "snapshot-path"],
)
def test_an_incompatible_fit_or_basis_is_refused(
    store: sqlite3.Connection, tmp_path: Path, change: Any, message: str
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    rewrite(path, change, reseal=True)

    with pytest.raises(HockeyModelError, match=message):
        replay_forecast(path)


def test_a_replay_under_other_feature_code_is_refused(
    store: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    monkeypatch.setattr("hockey_model.game_model.basis.FORM_WINDOW", 11)

    with pytest.raises(HockeyModelError, match="basis"):
        replay_forecast(path)


def test_a_missing_or_changed_snapshot_is_refused(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    snapshot = path.parent / _document(path)["snapshot"]["file"]
    snapshot.write_text(snapshot.read_text().replace("3.0", "4.0", 1))
    with pytest.raises(HockeyModelError, match="hash of the snapshot"):
        replay_forecast(path)

    snapshot.unlink()
    with pytest.raises(HockeyModelError, match="snapshot"):
        replay_forecast(path)


def test_a_replay_that_differs_names_the_game(store: sqlite3.Connection, tmp_path: Path) -> None:
    seed_forecast(store)
    path = export(store, tmp_path)
    rewrite(path, lambda d: d["games"][0]["prediction"].__setitem__("home_win", 0.5), reseal=True)

    result = replay_forecast(path)
    assert (result.match, result.mismatched) == (False, (9,))


def test_a_day_with_no_stored_game_writes_no_forecast(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)

    with pytest.raises(HockeyModelError, match="no game on 2026-01-25"):
        export(store, tmp_path, day=DAY.replace(day=25))
    assert not (tmp_path / "archived").exists()


def test_a_write_during_the_export_does_not_reach_the_snapshot(
    store: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_forecast(store)
    store.commit()
    (_, _, file) = store.execute("PRAGMA database_list").fetchone()
    real = export_module.take_snapshot

    def write_then_read(*args: Any) -> Any:
        other = sqlite3.connect(file)
        with other:
            other.execute("UPDATE mp_team_games SET xg_for = 9.5")
        other.close()
        return real(*args)

    monkeypatch.setattr(export_module, "take_snapshot", write_then_read)
    path = export(store, tmp_path)
    snapshot = json.loads((path.parent / _document(path)["snapshot"]["file"]).read_text())

    assert 9.5 not in [row[3] for row in snapshot["mp_team_games"]["rows"]]
    assert not store.in_transaction


@pytest.mark.parametrize(
    ("mode", "as_of", "message"),
    [
        ("archived", AS_OF, "as_of"),
        ("strict", None, "as_of"),
        ("restatement", utc("2026-02-01T00:00"), "future"),
        ("replayed", None, "mode"),
    ],
)
def test_a_mode_with_the_wrong_time_is_refused(
    store: sqlite3.Connection,
    tmp_path: Path,
    mode: str,
    as_of: datetime | None,
    message: str,
) -> None:
    seed_forecast(store)

    with pytest.raises(HockeyModelError, match=message):
        export(store, tmp_path, mode=mode, as_of=as_of)
    assert not (tmp_path / mode).exists()
