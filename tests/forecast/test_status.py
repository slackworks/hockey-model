"""Name the fits that need a rebuild, and the forecasts that an older fit made (#36)."""

import json
import sqlite3
from pathlib import Path

import pytest
from forecast_support import export, seed_forecast
from provenance_support import FIT, THROUGH, save_provenanced, seed_inputs
from seeding import add_game, add_team_form, utc

from hockey_model.forecast.status import artifact_status
from hockey_model.game_model.logistic import LogisticFit
from hockey_model.store.fits import FitRecord, save_fit
from hockey_model.types import HockeyModelError

LATER = utc("2027-01-01T00:00")


def _only_fit(conn: sqlite3.Connection) -> dict:
    (found,) = artifact_status(conn, None)["fits"]
    return found


def test_a_fit_over_unchanged_inputs_is_current(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    save_provenanced(store)
    found = _only_fit(store)

    assert (found["status"], found["needs_rebuild"], found["changed_inputs"]) == (
        "current",
        False,
        [],
    )
    assert found["labels"] == ["live"]
    assert found["newer_games"] == 0


@pytest.mark.parametrize(
    ("table", "game"),
    [("games", True), ("mp_team_games", False)],
    ids=["corrected-score", "later-moneypuck-row"],
)
def test_a_changed_input_makes_the_fit_stale(
    store: sqlite3.Connection, table: str, game: bool
) -> None:
    seed_inputs(store)
    save_provenanced(store)
    if game:
        add_game(store, 3, "2026-01-12T00:00", "TOR", "BOS", score=(0, 9), fetched_at=LATER)
    else:
        add_team_form(store, 3, "TOR", 0.1, 8.0, fetched_at=LATER)
    found = _only_fit(store)

    assert (found["status"], found["needs_rebuild"]) == ("stale", True)
    assert found["changed_inputs"] == [table]


def test_a_newer_result_is_counted_but_does_not_make_the_fit_stale(
    store: sqlite3.Connection,
) -> None:
    seed_inputs(store)
    save_provenanced(store)
    add_game(store, 4, "2026-01-15T00:00", "TOR", "BOS")
    found = _only_fit(store)

    assert (found["status"], found["newer_games"]) == ("current", 1)


def test_a_fit_with_another_basis_is_incompatible(
    store: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_inputs(store)
    save_provenanced(store)
    monkeypatch.setattr("hockey_model.game_model.basis.FORM_WINDOW", 11)
    found = _only_fit(store)

    assert (found["status"], found["needs_rebuild"]) == ("incompatible", True)


def test_a_legacy_fit_and_a_changed_row_are_named(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    save_fit(store, FitRecord(FIT, THROUGH, LATER))
    changed = save_provenanced(store)
    (text,) = store.execute("SELECT weights FROM model_fits WHERE fit_id=?", (changed,)).fetchone()
    weights = json.loads(text)
    weights["intercept"] = 5.0
    store.execute("UPDATE model_fits SET weights=? WHERE fit_id=?", (json.dumps(weights), changed))
    legacy, invalid = artifact_status(store, None)["fits"]

    assert (legacy["status"], legacy["needs_rebuild"], legacy["artifact_id"]) == (
        "legacy",
        False,
        None,
    )
    assert (invalid["status"], invalid["needs_rebuild"]) == ("invalid", True)
    assert "artifact_id" in invalid["reason"]


def test_each_forecast_says_whether_the_live_fit_made_it(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    old = export(store, tmp_path)
    save_provenanced(store, LogisticFit(FIT.features, 2.0, 0.1, dict(FIT.weights)))
    new = export(store, tmp_path, mode="restatement", as_of=utc("2026-01-20T12:00"))
    forecasts = artifact_status(store, tmp_path)["forecasts"]

    assert [(f["file"], f["mode"], f["uses_live_fit"]) for f in forecasts] == [
        (str(old), "archived", False),
        (str(new), "restatement", True),
    ]
    assert old.exists()


def test_an_empty_store_has_no_artifacts(store: sqlite3.Connection) -> None:
    status = artifact_status(store, None)

    assert (status["fits"], status["forecasts"]) == ([], [])


@pytest.mark.parametrize(
    ("folder", "message"),
    [("gone", "not a directory"), ("out/archived", "no forecast file"), ("empty", "no forecast")],
)
def test_a_directory_with_no_forecast_is_refused(
    store: sqlite3.Connection, tmp_path: Path, folder: str, message: str
) -> None:
    seed_forecast(store)
    export(store, tmp_path / "out")
    (tmp_path / "empty").mkdir()

    with pytest.raises(HockeyModelError, match=message):
        artifact_status(store, tmp_path / folder)


def test_a_live_fit_that_this_code_cannot_use_still_lists_the_forecasts(
    store: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_forecast(store)
    export(store, tmp_path)
    monkeypatch.setattr("hockey_model.game_model.basis.FORM_WINDOW", 11)
    status = artifact_status(store, tmp_path)

    assert [fit["status"] for fit in status["fits"]] == ["incompatible"]
    assert [f["uses_live_fit"] for f in status["forecasts"]] == [True]


def test_one_bad_forecast_file_is_named_and_the_others_are_listed(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    good = export(store, tmp_path)
    bad = good.parent / f"forecast-{'0' * 64}.json"
    bad.write_text("{")
    first, second = artifact_status(store, tmp_path)["forecasts"]

    assert (first["file"], second["file"]) == (str(bad), str(good))
    assert str(bad) in first["error"]
    assert (second["error"], second["uses_live_fit"]) == (None, True)


def test_with_no_live_fit_the_use_of_it_is_unknown(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed_forecast(store)
    export(store, tmp_path)
    store.execute("DELETE FROM fit_labels")

    assert artifact_status(store, tmp_path)["forecasts"][0]["uses_live_fit"] is None


@pytest.mark.parametrize(
    "weights",
    ["[]", "{", '{"artifact_id": "x", "provenance": {"basis": {}}}'],
    ids=["list", "not-json", "wrong-id"],
)
def test_a_damaged_row_is_invalid_and_does_not_stop_the_report(
    store: sqlite3.Connection, weights: str
) -> None:
    seed_inputs(store)
    save_provenanced(store)
    store.execute("UPDATE model_fits SET weights = ?", (weights,))

    assert _only_fit(store)["status"] == "invalid"
