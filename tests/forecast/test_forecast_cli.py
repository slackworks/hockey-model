"""The `fit`, `forecast`, `replay`, and `artifacts` commands (#36)."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from seeding import add_game

from hockey_model import cli, store_cli
from hockey_model.store.db import connect

SEASON = 20152016


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A store with two final games and one game to come, named by HOCKEY_MODEL_DB."""
    path = tmp_path / "store.db"
    conn = connect(path)
    add_game(conn, 2015020001, "2015-11-01T00:00", season=SEASON)
    add_game(conn, 2015020002, "2015-11-03T00:00", season=SEASON, home="BOS", away="TOR")
    add_game(conn, 2025020001, "2099-12-01T23:00", state="FUT", season=20992100)
    conn.commit()
    conn.close()
    monkeypatch.setenv("HOCKEY_MODEL_DB", str(path))
    monkeypatch.setenv("GITHUB_SHA", "feedbeef")
    return path


def _run(capsys: pytest.CaptureFixture[str], *args: str, code: int = 0) -> Any:
    assert cli.main(list(args)) == code
    return json.loads(capsys.readouterr().out)


def _fit(capsys: pytest.CaptureFixture[str]) -> Any:
    return _run(capsys, "fit", "--features", "", "--label", "live")


def test_fit_saves_and_names_its_artifact(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    saved = _fit(capsys)
    conn = connect(db)
    (weights,) = conn.execute("SELECT weights FROM model_fits").fetchone()
    conn.close()
    stored = json.loads(weights)

    assert saved["artifact_id"] == stored["artifact_id"]
    assert stored["provenance"]["code_revision"] == "feedbeef"
    assert stored["provenance"]["training"]["game_count"] == 2


def test_fit_stops_when_the_store_changes_under_it(
    db: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store_cli.fit_provenance

    def provenance_then_write(conn: sqlite3.Connection, *args: Any, **kwargs: Any) -> Any:
        record = real(conn, *args, **kwargs)
        conn.execute("UPDATE games SET home_score = 0 WHERE game_id = 2015020001")
        conn.commit()
        return record

    monkeypatch.setattr(store_cli, "fit_provenance", provenance_then_write)

    assert cli.main(["fit", "--features", ""]) == 2
    assert "changed while the fit ran" in capsys.readouterr().err
    conn = connect(db)
    assert conn.execute("SELECT COUNT(*) FROM model_fits").fetchone() == (0,)
    conn.close()


def test_fit_stops_when_a_newer_result_arrives_while_it_runs(
    db: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store_cli.fit_provenance

    def provenance_then_new_game(conn: sqlite3.Connection, *args: Any, **kwargs: Any) -> Any:
        record = real(conn, *args, **kwargs)
        add_game(conn, 2015020003, "2015-11-05T00:00", season=SEASON)
        conn.commit()
        return record

    monkeypatch.setattr(store_cli, "fit_provenance", provenance_then_new_game)

    assert cli.main(["fit", "--features", ""]) == 2
    assert "changed while the fit ran" in capsys.readouterr().err


def test_forecast_replay_and_artifacts(
    db: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fit = _fit(capsys)
    out = tmp_path / "out"
    made = _run(capsys, "forecast", "--date", "2099-12-01", "--out-dir", str(out))

    assert (made["mode"], made["games"], made["left_out"]) == ("archived", 1, 0)
    assert made["artifact_id"] == fit["artifact_id"]
    replayed = _run(capsys, "replay", made["file"])
    assert (replayed["match"], replayed["games"]) == (True, 1)
    status = _run(capsys, "artifacts", "--forecast-dir", str(out))
    assert [f["status"] for f in status["fits"]] == ["current"]
    assert [f["uses_live_fit"] for f in status["forecasts"]] == [True]
    assert "MoneyPuck" in status["limitations"][0]
    assert db.exists()


def test_artifacts_with_a_bad_forecast_file_exits_one(
    db: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _fit(capsys)
    folder = tmp_path / "out" / "archived"
    folder.mkdir(parents=True)
    (folder / f"forecast-{'0' * 64}.json").write_text("{")
    status = _run(capsys, "artifacts", "--forecast-dir", str(tmp_path / "out"), code=1)

    assert status["forecasts"][0]["error"]
    assert db.exists()


def test_forecast_of_a_past_time_takes_the_mode_and_the_fit_id(
    db: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fit = _fit(capsys)
    made = _run(
        capsys,
        "forecast",
        "--date",
        "2015-10-31",
        "--mode",
        "restatement",
        "--as-of",
        "2015-11-01T00:00:00+00:00",
        "--fit-id",
        str(fit["fit_id"]),
        "--out-dir",
        str(tmp_path / "out"),
    )

    assert (made["mode"], made["games"]) == ("restatement", 1)
    assert db.exists()


def test_replay_that_differs_exits_one(
    db: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from forecast_support import rewrite

    _fit(capsys)
    made = _run(capsys, "forecast", "--date", "2099-12-01", "--out-dir", str(tmp_path / "out"))
    path = Path(made["file"])
    rewrite(path, lambda d: d["games"][0]["prediction"].__setitem__("home_win", 0.5), reseal=True)

    assert _run(capsys, "replay", str(path), code=1)["match"] is False
    assert db.exists()


@pytest.mark.parametrize("value", ["yesterday", "2015-11-01T00:00:00"])
def test_a_bad_as_of_is_refused(
    db: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path, value: str
) -> None:
    _fit(capsys)
    code = cli.main(
        [
            "forecast",
            "--date",
            "2015-10-31",
            "--mode",
            "strict",
            "--as-of",
            value,
            "--out-dir",
            str(tmp_path / "out"),
        ]
    )

    assert code == 2
    assert "as_of" in capsys.readouterr().err.replace("as-of", "as_of")
    assert db.exists()
