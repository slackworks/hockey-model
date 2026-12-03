"""The published contract of the backtest files: the schema, the CSV columns, and the check."""

import json
import re
import sqlite3
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from backtest.test_runner_store import PLAN, seed
from mutation_copy import require_path
from report_script_support import GAMES_HEADER, valid_backtest

from hockey_model import backtest_contract, cli
from hockey_model.backtest.eligibility import SeasonCount
from hockey_model.backtest.game_records import GameRecord, write_game_records
from hockey_model.backtest.metrics import CalibrationBin
from hockey_model.backtest.runner import (
    HOME_RATE,
    RECORDED_RUNS,
    BacktestReport,
    ScoredRun,
    run_backtest,
)
from hockey_model.backtest_contract import (
    BACKTEST_MISMATCH_EXIT,
    BACKTEST_SCHEMA_FILE,
    BACKTEST_SCHEMA_VERSION,
    GAMES_CSV_COLUMNS,
    backtest_payload,
    check_backtest,
    check_games_csv,
)
from hockey_model.game_model.features import FEATURES
from hockey_model.game_model.imputation import FeatureQuality
from hockey_model.json_schema import packaged_schema
from hockey_model.types import HockeyModelError


def _names(cls: Any) -> set[str]:
    return {f.name for f in fields(cls)}


def _closed_object(node: dict) -> set[str]:
    """Return the properties of a schema object that allows no other and requires each one."""
    assert node["additionalProperties"] is False
    assert set(node["required"]) == set(node["properties"])
    return set(node["properties"])


def test_the_schema_has_the_fields_of_the_report_dataclasses() -> None:
    schema = packaged_schema(BACKTEST_SCHEMA_FILE)
    props = schema["properties"]
    assert _closed_object(schema) == _names(BacktestReport) | {"schema_version"}
    run = props["runs"]["items"]
    assert _closed_object(run) == _names(ScoredRun)
    assert _closed_object(run["properties"]["calibration"]["items"]) == _names(CalibrationBin)
    assert _closed_object(props["coverage"]["items"]) == _names(SeasonCount)
    assert _closed_object(props["imputation"]["items"]) == _names(FeatureQuality)
    assert props["schema_version"] == {"const": BACKTEST_SCHEMA_VERSION}
    assert set(run["properties"]["name"]["enum"]) == {HOME_RATE, *RECORDED_RUNS}


def test_a_report_of_a_real_run_passes_the_schema(store: sqlite3.Connection) -> None:
    seed(store, range(1, 8))
    report, _ = run_backtest(store, PLAN, candidates=FEATURES)
    payload = backtest_payload(report)
    assert payload["schema_version"] == BACKTEST_SCHEMA_VERSION
    assert [run["name"] for run in payload["runs"]] == [HOME_RATE, *RECORDED_RUNS]
    check_backtest(json.loads(json.dumps(payload)))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param({"schema_version": 2}, "schema_version", id="another_version"),
        pytest.param({"live_features": "rest"}, "live_features", id="not_a_list"),
        pytest.param({"extra": 1}, "extra", id="a_new_field"),
        pytest.param({"success": "yes"}, "success", id="not_a_boolean"),
        pytest.param({"validation": {"elo": {"actual": 1.0}}}, "guess", id="no_guess_score"),
        pytest.param({"validation": {"elo": {"actual": float("nan")}}}, "JSON", id="nan"),
    ],
)
def test_a_report_that_does_not_match_is_refused(change: dict, message: str) -> None:
    with pytest.raises(HockeyModelError, match=message):
        check_backtest(valid_backtest(**change))


def test_the_columns_are_the_fields_of_a_game_record() -> None:
    assert tuple(f.name for f in fields(GameRecord)) == GAMES_CSV_COLUMNS
    assert ",".join(GAMES_CSV_COLUMNS) == GAMES_HEADER


def test_the_header_of_the_written_csv_passes(tmp_path: Path) -> None:
    path = tmp_path / "games.csv"
    write_game_records(path, [])
    check_games_csv(path, [])


@pytest.mark.parametrize(
    "header",
    [
        pytest.param("", id="empty"),
        pytest.param("Not Found\n", id="not_a_csv"),
        pytest.param(GAMES_HEADER.replace("home_win_prob", "home_prob") + "\n", id="renamed"),
        pytest.param(GAMES_HEADER.removesuffix(",home_won") + "\n", id="removed"),
        pytest.param(GAMES_HEADER + ",extra\n", id="added"),
        pytest.param(GAMES_HEADER.replace("home,away", "away,home") + "\n", id="reordered"),
    ],
)
def test_another_header_is_refused(tmp_path: Path, header: str) -> None:
    path = tmp_path / "games.csv"
    path.write_text(header, encoding="utf-8")
    with pytest.raises(HockeyModelError, match=re.escape(GAMES_HEADER)):
        check_games_csv(path, [])


@pytest.mark.parametrize("content", [None, b"\xff\xfe\n"], ids=["missing", "not_utf8"])
def test_a_csv_that_cannot_be_read_names_the_file(tmp_path: Path, content: bytes | None) -> None:
    path = tmp_path / "games.csv"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(HockeyModelError, match=r"cannot read .*games\.csv"):
        check_games_csv(path, [])


def _files(tmp_path: Path, report: str, header: str) -> list[str]:
    (tmp_path / "backtest.json").write_text(report, encoding="utf-8")
    (tmp_path / "games.csv").write_text(header + "\n", encoding="utf-8")
    return [
        "backtest-check",
        "--report",
        str(tmp_path / "backtest.json"),
        "--games",
        str(tmp_path / "games.csv"),
    ]


def test_the_command_accepts_files_that_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _files(tmp_path, json.dumps(valid_backtest()), GAMES_HEADER)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": BACKTEST_SCHEMA_VERSION,
        "columns": list(GAMES_CSV_COLUMNS),
    }


@pytest.mark.parametrize(
    ("report", "header", "message"),
    [
        pytest.param("<html>", GAMES_HEADER, "cannot read the backtest report", id="not_json"),
        pytest.param("[]", GAMES_HEADER, "not a JSON object", id="not_an_object"),
        pytest.param("{}", GAMES_HEADER, "required property", id="empty_object"),
        pytest.param("{}", GAMES_HEADER, "backtest.json does not match", id="names_file"),
        pytest.param(json.dumps(valid_backtest()), "game_id", "columns", id="bad_header"),
    ],
)
def test_the_command_refuses_files_that_do_not_match(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    report: str,
    header: str,
    message: str,
) -> None:
    assert cli.main(_files(tmp_path, report, header)) == BACKTEST_MISMATCH_EXIT
    captured = capsys.readouterr()
    assert message in captured.err
    assert message in json.loads(captured.out)["error"]


def test_the_shell_helper_reads_the_exit_code_of_the_command() -> None:
    helper = require_path(Path(__file__).resolve().parents[1] / "scripts" / "backtest-check.sh")
    assert f"\nBACKTEST_MISMATCH={BACKTEST_MISMATCH_EXIT}\n" in helper.read_text(encoding="utf-8")


def test_a_missing_schema_is_not_a_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backtest_contract, "BACKTEST_SCHEMA_FILE", "absent.schema.json")
    assert cli.main(_files(tmp_path, json.dumps(valid_backtest()), GAMES_HEADER)) == 2
    assert "absent.schema.json" in capsys.readouterr().err


def test_a_schema_that_the_validator_refuses_is_not_a_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild cannot fix a bad schema, so the command must not ask for one."""
    schema = {"type": "string", "format": "date-time"}
    monkeypatch.setattr(backtest_contract, "packaged_schema", lambda _: schema)
    assert cli.main(_files(tmp_path, json.dumps(valid_backtest()), GAMES_HEADER)) == 2
    assert "has no checker here" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["backtest.json", "games.csv"])
def test_a_file_that_the_system_refuses_to_read_is_not_a_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A directory stands for a read fault, such as EACCES or EIO."""
    args = _files(tmp_path, json.dumps(valid_backtest()), GAMES_HEADER)
    (tmp_path / name).unlink()
    (tmp_path / name).mkdir()
    assert cli.main(args) == 2
    assert name in capsys.readouterr().err


def test_the_csv_of_a_real_run_matches_the_row_counts_of_its_report(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    seed(store, range(1, 8))
    report, records = run_backtest(store, PLAN, candidates=FEATURES)
    path = tmp_path / "games.csv"
    write_game_records(path, records)
    runs = backtest_payload(report)["runs"]
    check_games_csv(path, runs)
    whole = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(whole[:-1]), encoding="utf-8")
    with pytest.raises(HockeyModelError, match="rows"):
        check_games_csv(path, runs)


def _row(run: str) -> str:
    return f"1,2026-11-04T00:00:00.000000+00:00,TOR,BOS,{run},0.5,True\n"


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        pytest.param("", "rows", id="no_row"),
        pytest.param(_row("elo") * 2, "rows", id="one_more"),
        pytest.param(_row("model"), "rows", id="unknown_run"),
        pytest.param("1,2026-11-04\n", "row 2", id="cut_row"),
        pytest.param(_row("elo") + '1,"TOR', "cannot read", id="cut_quote"),
    ],
)
def test_rows_that_do_not_match_the_report_are_refused(
    tmp_path: Path, rows: str, message: str
) -> None:
    path = tmp_path / "games.csv"
    path.write_text(f"{GAMES_HEADER}\n{rows}", encoding="utf-8")
    with pytest.raises(HockeyModelError, match=message):
        check_games_csv(path, [{"name": "elo", "games": 1}, {"name": "home_rate", "games": 1}])
