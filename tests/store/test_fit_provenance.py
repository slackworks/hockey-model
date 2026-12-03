"""A saved fit records where it came from, and a changed record is refused (#36)."""

import json
import sqlite3
from collections.abc import Callable
from typing import Any

import pytest
from provenance_support import (
    CREATED,
    FIT,
    THROUGH,
    TRAINED_THROUGH,
    save_provenanced,
    seed_inputs,
)
from seeding import add_game, add_team_form, utc

from hockey_model.store.db import StoreError
from hockey_model.store.fits import FitRecord, FitRef, load_fit, save_fit
from hockey_model.store.provenance import fit_provenance, training_inputs

REREAD = utc("2027-01-01T00:00")


def _weights(conn: sqlite3.Connection, fit_id: int) -> dict[str, Any]:
    (text,) = conn.execute("SELECT weights FROM model_fits WHERE fit_id=?", (fit_id,)).fetchone()
    return json.loads(text)


def _rewrite(
    conn: sqlite3.Connection, fit_id: int, change: Callable[[dict[str, Any]], None]
) -> None:
    weights = _weights(conn, fit_id)
    change(weights)
    conn.execute("UPDATE model_fits SET weights=? WHERE fit_id=?", (json.dumps(weights), fit_id))


def test_a_saved_fit_records_its_provenance(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    artifact = load_fit(store, FitRef(fit_id=save_provenanced(store)))

    assert artifact.artifact_id is not None
    assert len(artifact.artifact_id) == 64
    provenance = artifact.provenance
    assert provenance is not None
    assert [entry["name"] for entry in provenance["basis"]["features"]] == ["xg_form", "rest"]
    assert provenance["hyperparameters"]["l2"] == 1.0
    assert provenance["training"]["through_season"] == THROUGH
    assert provenance["training"]["game_count"] == 3
    assert set(provenance["training"]["inputs"]) == {
        "games",
        "goalie_games",
        "mp_team_games",
        "mp_goalie_games",
    }
    assert provenance["code_revision"] == "abc123"
    assert provenance["package_version"]
    assert provenance["parents"] == [provenance["training"]["inputs_sha256"]]


def test_the_id_holds_no_clock_time(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    first = load_fit(store, FitRef(fit_id=save_provenanced(store)))
    later = fit_provenance(store, FIT.features, THROUGH, TRAINED_THROUGH, code_revision="abc123")
    second_id = save_fit(
        store,
        FitRecord(
            FIT, THROUGH, utc("2027-01-01T00:00"), trained_through=TRAINED_THROUGH, provenance=later
        ),
    )

    assert load_fit(store, FitRef(fit_id=second_id)).artifact_id == first.artifact_id


def test_a_changed_training_input_changes_its_hash(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    before = training_inputs(store, THROUGH, TRAINED_THROUGH)["inputs"]
    add_game(store, 2, "2026-01-10T00:00", "BOS", "TOR", score=(1, 4), fetched_at=REREAD)
    after = training_inputs(store, THROUGH, TRAINED_THROUGH)["inputs"]

    assert after["games"] != before["games"]
    assert after["mp_team_games"] == before["mp_team_games"]


def test_a_reread_with_the_same_values_keeps_the_hashes(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    before = training_inputs(store, THROUGH, TRAINED_THROUGH)
    add_game(store, 2, "2026-01-10T00:00", "BOS", "TOR", fetched_at=REREAD)

    assert training_inputs(store, THROUGH, TRAINED_THROUGH) == before


def test_a_game_after_the_cutoff_is_not_a_training_input(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    before = training_inputs(store, THROUGH, TRAINED_THROUGH)
    add_game(store, 4, "2026-01-15T00:00", "TOR", "BOS")
    add_team_form(store, 4, "TOR", 5.0, 1.0)

    assert training_inputs(store, THROUGH, TRAINED_THROUGH) == before


@pytest.mark.parametrize(
    "change",
    [
        lambda w: w.__setitem__("intercept", 0.2),
        lambda w: w["features"].__setitem__("rest", 0.06),
        lambda w: w.__setitem__("trained_through", "2026-01-13T00:00:00.000000+00:00"),
        lambda w: w["provenance"]["training"].__setitem__("game_count", 4),
        lambda w: w["provenance"].__setitem__("parents", []),
        lambda w: w.__setitem__("artifact_id", "0" * 64),
        lambda w: w.pop("artifact_id"),
        lambda w: w.pop("provenance"),
    ],
    ids=[
        "intercept",
        "weight",
        "cutoff",
        "training",
        "parents",
        "hash",
        "no-hash",
        "no-provenance",
    ],
)
def test_an_altered_record_is_refused(
    store: sqlite3.Connection, change: Callable[[dict[str, Any]], None]
) -> None:
    seed_inputs(store)
    fit_id = save_provenanced(store)
    _rewrite(store, fit_id, change)

    with pytest.raises(StoreError, match="run `hockey-model fit` again"):
        load_fit(store, FitRef(fit_id=fit_id))


@pytest.mark.parametrize(
    ("column", "value"),
    [("features", '["rest", "xg_form"]'), ("fit_through_season", 20242025)],
    ids=["feature-order", "season"],
)
def test_an_altered_column_is_refused(
    store: sqlite3.Connection, column: str, value: object
) -> None:
    seed_inputs(store)
    fit_id = save_provenanced(store)
    store.execute(f"UPDATE model_fits SET {column}=? WHERE fit_id=?", (value, fit_id))

    with pytest.raises(StoreError, match="artifact_id"):
        load_fit(store, FitRef(fit_id=fit_id))


def test_a_fit_whose_basis_differs_from_the_code_is_refused(
    store: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_inputs(store)
    fit_id = save_provenanced(store)
    monkeypatch.setattr("hockey_model.game_model.basis.FORM_WINDOW", 11)

    with pytest.raises(StoreError, match="basis"):
        load_fit(store, FitRef(fit_id=fit_id))


def test_a_fit_saved_without_provenance_loads_as_legacy(store: sqlite3.Connection) -> None:
    fit_id = save_fit(store, FitRecord(FIT, THROUGH, CREATED))
    artifact = load_fit(store, FitRef(fit_id=fit_id))

    assert artifact.artifact_id is None
    assert artifact.provenance is None


def test_the_sources_name_the_archived_payloads(store: sqlite3.Connection) -> None:
    seed_inputs(store)
    store.execute("INSERT INTO payloads VALUES ('aa', x'00', 1)")
    row = (
        "INSERT INTO observations (source, url, fetched_at, status, sha256, parser)"
        " VALUES ('nhl_scores', 'u', '2026-01-01', 'ok', ?, 'p:1')"
    )
    store.execute(row, ("aa",))
    store.execute(row, (None,))
    provenance = fit_provenance(store, FIT.features, THROUGH, TRAINED_THROUGH, code_revision=None)

    source = provenance["sources"]["nhl_scores"]
    assert (source["observations"], source["without_payload"]) == (2, 1)
    assert len(source["payloads_sha256"]) == 64
    assert provenance["code_revision"] is None
