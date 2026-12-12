"""Tests for model-report-gate.sh, with fake `gh` and `uv` on PATH (#453)."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from model_report_support import LATER, model_game, model_report, save_report
from report_script_support import DAY, _calls, _env, _run, due_json

from hockey_model.model_report_index import add_build, index_entry

_TAG = f"model-reports-{DAY}"
_QUEUED = (
    '{"workflow_runs":[{"id":1,"path":".github/workflows/daily-prepare.yml",'
    '"event":"workflow_dispatch"}]}'
)


def _gate(
    fakes: Path, tmp_path: Path, *args: str, due: str | None = None, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due or due_json(), **extra)
    return _run("model-report-gate.sh", env, *args)


def _decided(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_gate_stays_due_after_the_first_puck_drop(fakes: Path, tmp_path: Path) -> None:
    due = due_json(due=False, puck_drop_passed=True, last_puck_drop_passed=False)
    assert _decided(_gate(fakes, tmp_path, due=due)) == {
        "due": True,
        "publish": True,
        "tag": _TAG,
        "reason": "due",
        "date": DAY,
    }


def test_a_published_day_is_replaced_while_a_game_is_ahead(fakes: Path, tmp_path: Path) -> None:
    decided = _decided(_gate(fakes, tmp_path, FAKE_RELEASES=f"{_TAG}\n"))
    assert (decided["due"], decided["reason"]) == (True, "replace")


def test_the_daily_release_does_not_count_as_a_model_report(fakes: Path, tmp_path: Path) -> None:
    decided = _decided(_gate(fakes, tmp_path, FAKE_RELEASES=f"reports-{DAY}\n"))
    assert decided["reason"] == "due"


def test_after_the_last_puck_drop_a_first_report_publishes_late(
    fakes: Path, tmp_path: Path
) -> None:
    due = due_json(last_puck_drop_passed=True)
    decided = _decided(_gate(fakes, tmp_path, due=due))
    assert (decided["due"], decided["publish"], decided["reason"]) == (True, True, "late")


def _release_files(tmp_path: Path, *, with_index: bool, listed: bool = True) -> dict[str, str]:
    """Return the environment of a release with one report file, and maybe its index."""
    remote = tmp_path / "remote"
    path = save_report(model_report(model_game()), remote)
    names = [path.name]
    if with_index:
        index = add_build(None, DAY, index_entry(model_report(model_game()), path.read_bytes()))
        if not listed:
            index = add_build(None, DAY, index_entry(model_report(generated_at=LATER), b"x"))
        (remote / f"index-{DAY}.json").write_text(json.dumps(index), encoding="utf-8")
        names.append(f"index-{DAY}.json")
    return {
        "FAKE_RELEASES": f"{_TAG}\n",
        "FAKE_ASSETS": "\n".join(names),
        "FAKE_REMOTE_DIR": str(remote),
    }


@pytest.mark.parametrize(
    ("with_index", "listed", "expected"),
    [
        (True, True, (False, False, "all-started")),
        (False, True, (True, True, "repair")),
        (True, False, (True, True, "repair")),
    ],
)
def test_after_the_last_puck_drop_a_broken_release_is_due_again(
    fakes: Path, tmp_path: Path, with_index: bool, listed: bool, expected: tuple[bool, bool, str]
) -> None:
    """A failed index upload leaves report files that no index lists, and no build repairs it."""
    env = _release_files(tmp_path, with_index=with_index, listed=listed)
    due = due_json(last_puck_drop_passed=True)
    decided = _decided(_gate(fakes, tmp_path, due=due, **env))
    assert (decided["due"], decided["publish"], decided["reason"]) == expected


def test_a_release_with_no_asset_is_due_again_after_the_last_puck_drop(
    fakes: Path, tmp_path: Path
) -> None:
    due = due_json(last_puck_drop_passed=True)
    decided = _decided(_gate(fakes, tmp_path, due=due, FAKE_RELEASES=f"{_TAG}\n"))
    assert decided["reason"] == "repair"


def test_the_gate_reads_no_asset_while_a_game_is_ahead(fakes: Path, tmp_path: Path) -> None:
    _decided(_gate(fakes, tmp_path, FAKE_RELEASES=f"{_TAG}\n"))
    assert not any("release view" in call for call in _calls(tmp_path))


def test_a_dry_run_reads_no_release(fakes: Path, tmp_path: Path) -> None:
    decided = _decided(_gate(fakes, tmp_path, "--dry-run"))
    assert (decided["due"], decided["publish"], decided["reason"]) == (True, False, "dry-run")
    assert not any(call.startswith("gh ") for call in _calls(tmp_path))


def test_the_gate_passes_the_day_and_the_prepare_window_on(fakes: Path, tmp_path: Path) -> None:
    ends = "2026-11-04T18:00:00Z"
    _decided(_gate(fakes, tmp_path, "--date", DAY, "--prep-ends", ends, "--margin-seconds", "600"))
    call = next(c for c in _calls(tmp_path) if "report-due" in c)
    assert f"--date {DAY}" in call
    assert f"--prep-ends {ends}" in call
    assert "--margin-seconds 600" in call


def test_a_prepare_that_outlasts_the_last_game_skips_the_run(fakes: Path, tmp_path: Path) -> None:
    due = due_json(prep_blocks_model_report=True)
    result = _gate(fakes, tmp_path, due=due)
    assert _decided(result)["reason"] == "prepare-wait"
    assert _decided(result)["due"] is False
    assert "::warning::" in result.stderr


def test_a_forced_run_does_not_skip_for_a_prepare(fakes: Path, tmp_path: Path) -> None:
    due = due_json(prep_blocks_model_report=True)
    assert _decided(_gate(fakes, tmp_path, "--force", due=due))["due"] is True


def test_a_run_that_only_replaces_stands_aside_for_a_manual_prepare(
    fakes: Path, tmp_path: Path
) -> None:
    """The build would take the one waiting slot of the store group (#295)."""
    result = _gate(fakes, tmp_path, FAKE_RELEASES=f"{_TAG}\n", FAKE_RUNS_JSON=_QUEUED)
    assert (_decided(result)["due"], _decided(result)["reason"]) == (False, "manual-wait")


def test_a_day_with_no_release_does_not_stand_aside(fakes: Path, tmp_path: Path) -> None:
    assert _decided(_gate(fakes, tmp_path, FAKE_RUNS_JSON=_QUEUED))["due"] is True


def test_only_the_release_calls_see_the_token(fakes: Path, tmp_path: Path) -> None:
    log = tmp_path / "env.log"
    _decided(_gate(fakes, tmp_path, FAKE_ENV_LOG=str(log), GH_TOKEN="a-token"))
    lines = log.read_text(encoding="utf-8").splitlines()
    assert all(
        " GH_TOKEN=unset REPORT_GH_TOKEN=unset" in f" {line.split(' ', 1)[1]}"
        for line in lines
        if line.startswith("uv ")
    ), lines
    assert any(line.startswith("gh GH_TOKEN=a-token") for line in lines)


def test_a_failed_release_lookup_fails_the_gate(fakes: Path, tmp_path: Path) -> None:
    result = _gate(fakes, tmp_path, FAKE_GH_FAIL="1")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "lookup" in result.stderr


def test_a_feed_with_only_games_outside_the_day_fails_the_gate(fakes: Path, tmp_path: Path) -> None:
    result = _gate(fakes, tmp_path, due=due_json(games=0, games_outside_window=2))
    assert result.returncode == 1
    assert "outside" in result.stderr


@pytest.mark.parametrize(
    "field", ["last_puck_drop_passed", "prep_blocks_model_report", "games", "date"]
)
def test_a_payload_without_a_field_fails_the_gate(fakes: Path, tmp_path: Path, field: str) -> None:
    payload = json.loads(due_json())
    del payload[field]
    result = _gate(fakes, tmp_path, due=json.dumps(payload))
    assert result.returncode == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    "args",
    [("--nope",), ("--date", "2026-02-30"), ("--date",), ("--margin-seconds", "x")],
)
def test_a_bad_argument_exits_2(fakes: Path, tmp_path: Path, args: tuple[str, ...]) -> None:
    assert _gate(fakes, tmp_path, *args).returncode == 2


def test_help_prints_the_usage(fakes: Path, tmp_path: Path) -> None:
    result = _gate(fakes, tmp_path, "--help")
    assert result.returncode == 0
    assert "Usage: model-report-gate.sh" in result.stdout


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [((), "due=true"), (("--prefix", "model_"), "model_due=true")],
)
def test_gate_outputs_can_prefix_each_key(
    fakes: Path, tmp_path: Path, prefix: tuple[str, ...], expected: str
) -> None:
    gate = tmp_path / "gate.json"
    gate.write_text(
        json.dumps({"due": True, "publish": False, "date": DAY, "reason": "due"}),
        encoding="utf-8",
    )
    result = _run("gate-outputs.sh", _env(fakes, tmp_path), str(gate), *prefix)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == expected
    start = expected.removesuffix("due=true")
    assert lines[1:] == [f"{start}publish=false", f"{start}day={DAY}"]


def test_gate_outputs_refuses_a_prefix_that_could_add_a_line(fakes: Path, tmp_path: Path) -> None:
    gate = tmp_path / "gate.json"
    gate.write_text("{}", encoding="utf-8")
    result = _run("gate-outputs.sh", _env(fakes, tmp_path), str(gate), "--prefix", "a=1\nb")
    assert result.returncode == 2
