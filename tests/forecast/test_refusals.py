"""A bad forecast or snapshot file is refused with its path and a fix (#36)."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forecast_support import export, rewrite, seed_forecast

from hockey_model.forecast.replay import read_forecast, replay_forecast
from hockey_model.game_model.basis import feature_basis
from hockey_model.types import HockeyModelError


def _exported(conn: sqlite3.Connection, tmp_path: Path) -> Path:
    seed_forecast(conn)
    return export(conn, tmp_path)


def _replace_snapshot(path: Path, data: bytes) -> None:
    """Put ``data`` in place of the snapshot, with a forecast that names its hash."""
    digest = hashlib.sha256(data).hexdigest()
    name = f"snapshot-{digest}.json"
    (path.parent / name).write_bytes(data)
    rewrite(
        path, lambda d: d.__setitem__("snapshot", {"file": name, "sha256": digest}), reseal=True
    )


def _snapshot_of(path: Path) -> dict[str, Any]:
    name = json.loads(path.read_text())["snapshot"]["file"]
    return json.loads((path.parent / name).read_text())


def _other_columns(tables: dict[str, Any]) -> object:
    tables["games"]["columns"] = ["game_id"]
    return tables


def _no_table(tables: dict[str, Any]) -> object:
    del tables["games"]
    return tables


def _short_row(tables: dict[str, Any]) -> object:
    tables["games"]["rows"][0] = [1]
    return tables


def _not_a_number(tables: dict[str, Any]) -> object:
    tables["mp_team_games"]["rows"][0][3] = float("nan")
    return tables


def _text_score(tables: dict[str, Any]) -> object:
    for row in tables["mp_team_games"]["rows"]:
        row[3] = "many"
    return tables


@pytest.mark.parametrize(
    "damage",
    [_other_columns, _no_table, _short_row, _not_a_number, _text_score, lambda _: [1]],
    ids=["columns", "table", "row", "nan", "type", "list"],
)
def test_a_snapshot_that_does_not_fit_is_refused(
    store: sqlite3.Connection, tmp_path: Path, damage: Callable[[dict[str, Any]], object]
) -> None:
    path = _exported(store, tmp_path)
    _replace_snapshot(path, json.dumps(damage(_snapshot_of(path))).encode())

    with pytest.raises(HockeyModelError, match=r"forecast file .*the snapshot"):
        replay_forecast(path)


def test_a_snapshot_without_a_predicted_game_is_refused(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _exported(store, tmp_path)
    tables = _snapshot_of(path)
    tables["games"]["rows"] = []
    _replace_snapshot(path, json.dumps(tables).encode())

    with pytest.raises(HockeyModelError, match="does not hold the game"):
        replay_forecast(path)


def test_a_feature_with_no_basis_is_refused() -> None:
    with pytest.raises(ValueError, match="no basis for the feature"):
        feature_basis(["luck"])


def test_a_snapshot_that_is_not_json_is_refused(store: sqlite3.Connection, tmp_path: Path) -> None:
    path = _exported(store, tmp_path)
    _replace_snapshot(path, b"not json")

    with pytest.raises(HockeyModelError, match=r"forecast file .*the snapshot"):
        replay_forecast(path)


def test_a_schema_failure_names_the_file(store: sqlite3.Connection, tmp_path: Path) -> None:
    path = _exported(store, tmp_path)
    rewrite(path, lambda d: d.pop("mode"), reseal=True)

    with pytest.raises(HockeyModelError, match=f"forecast file {path}.*mode"):
        read_forecast(path)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["fit"].__setitem__("artifact_id", "0" * 64),
        lambda d: d["fit"].__setitem__("provenance_status", "legacy"),
        lambda d: d["fit"].__setitem__("weights", "[]"),
    ],
    ids=["id", "status", "weights"],
)
def test_a_fit_entry_that_disagrees_with_itself_is_refused(
    store: sqlite3.Connection, tmp_path: Path, change: Callable[[dict[str, Any]], object]
) -> None:
    path = _exported(store, tmp_path)
    rewrite(path, change, reseal=True)

    with pytest.raises(HockeyModelError, match=f"forecast file {path}.*artifact_id"):
        read_forecast(path)


def test_an_incompatible_replay_names_the_code_that_wrote_the_file(
    store: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _exported(store, tmp_path)
    monkeypatch.setattr("hockey_model.game_model.basis.FORM_WINDOW", 11)

    with pytest.raises(HockeyModelError, match="abc123") as raised:
        replay_forecast(path)
    assert str(path) in str(raised.value)
    assert "hockey-model fit" not in str(raised.value)
