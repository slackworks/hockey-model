"""Tests for the commands that the model report publish scripts call (#453)."""

import json
from pathlib import Path
from typing import Any

import pytest
from model_report_support import DAY, LATER, model_game, model_report, save_report

from hockey_model.cli import main
from hockey_model.model_report_index import check_model_report_index


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    assert main(list(args)) == 0, capsys.readouterr().err
    return json.loads(capsys.readouterr().out)


def test_decide_prints_the_gate_decision(capsys: pytest.CaptureFixture[str]) -> None:
    args = ("model-report-decide", "--games", "3", "--ahead", "true")
    assert _run(capsys, *args, "--published", "true") == {
        "due": True,
        "publish": True,
        "reason": "replace",
        "lookup_needed": False,
    }
    assert _run(capsys, *args)["lookup_needed"] is True
    assert _run(capsys, *args, "--dry-run")["reason"] == "dry-run"
    past = ("model-report-decide", "--games", "3", "--ahead", "false", "--published", "true")
    assert _run(capsys, *past)["reason"] == "all-started"


def test_decide_repairs_an_incomplete_release_after_the_last_puck_drop(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ("model-report-decide", "--games", "3", "--ahead", "false", "--published", "true")
    assert _run(capsys, *args, "--complete", "false")["reason"] == "repair"
    assert _run(capsys, *args, "--complete", "true")["reason"] == "all-started"


def test_reindex_writes_the_index_of_the_report_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = tmp_path / "files"
    save_report(model_report(model_game()), files)
    save_report(model_report(model_game(), generated_at=LATER), files)
    # The release also holds the index, which is not a report file.
    (files / f"index-{DAY}.json").write_text("not a report", encoding="utf-8")
    out = tmp_path / "index.json"
    printed = _run(
        capsys, "model-report-reindex", "--date", DAY, "--files-dir", str(files), "--out", str(out)
    )
    assert printed == {"date": DAY, "builds": 2, "out": str(out)}
    index = json.loads(out.read_text(encoding="utf-8"))
    check_model_report_index(index)
    assert len(index["builds"]) == 2


def test_reindex_of_no_report_file_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "index.json"
    printed = _run(
        capsys,
        "model-report-reindex",
        "--date",
        DAY,
        "--files-dir",
        str(tmp_path),
        "--out",
        str(out),
    )
    assert printed == {"date": DAY, "builds": 0, "out": None}
    assert not out.exists()


def test_reindex_refuses_a_missing_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wrong path must not read as a release with no report file."""
    args = ["model-report-reindex", "--date", DAY, "--out", str(tmp_path / "index.json")]
    assert main([*args, "--files-dir", str(tmp_path / "absent")]) == 2
    assert "absent" in capsys.readouterr().err


def test_prepare_writes_the_handoff(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = save_report(model_report(model_game()), tmp_path / "built")
    out = tmp_path / "out"
    printed = _run(capsys, "model-report-prepare", "--report", str(report), "--out-dir", str(out))
    assert printed["publish"] is True
    assert printed["reason"] == "first-build"
    assert sorted(p.name for p in out.iterdir()) == ["SHA256SUMS", "entry.json", report.name]


def test_prepare_reads_the_index_and_marks_a_rebuilt_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = tmp_path / "files"
    save_report(model_report(model_game()), files)
    index = tmp_path / "index.json"
    _run(
        capsys,
        "model-report-reindex",
        "--date",
        DAY,
        "--files-dir",
        str(files),
        "--out",
        str(index),
    )
    report = save_report(model_report(model_game(), generated_at=LATER), tmp_path / "built")
    out = tmp_path / "out"
    args = ("model-report-prepare", "--report", str(report), "--out-dir", str(out))
    printed = _run(capsys, *args, "--index", str(index), "--rebuilt")
    assert printed["publish"] is False
    assert sorted(p.name for p in out.iterdir()) == ["SHA256SUMS", "index-rebuilt.json"]


def test_prepare_names_a_rule_that_the_report_breaks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = save_report(model_report(model_game(1), model_game(1)), tmp_path)
    args = ["model-report-prepare", "--report", str(report), "--out-dir", str(tmp_path / "out")]
    assert main(args) == 2
    assert "appears twice" in capsys.readouterr().err
