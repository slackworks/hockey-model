"""Tests for build-model-report.sh, with fake `gh` and `uv` on PATH (#453).

The fake `uv` runs the real publish commands, and it copies a prepared file in place of the
model run.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from model_report_support import DAY, LATER, PAST, TAG, model_game, model_report, save_report
from report_script_support import _calls, _env, _run, due_json, store_path

from hockey_model.model_report_index import add_build, index_entry


def _build(
    fakes: Path,
    tmp_path: Path,
    report: dict[str, Any],
    *args: str,
    **extra: str,
) -> subprocess.CompletedProcess[str]:
    store = store_path(tmp_path)
    store.parent.mkdir(exist_ok=True)
    (store.parent / f"prepared-{DAY}").touch()
    built = save_report(report, tmp_path / "model")
    settings = {"HOCKEY_MODEL_DB": str(store), "FAKE_MODEL_REPORT": str(built), **extra}
    env = _env(fakes, tmp_path, **settings)
    out = str(tmp_path / "out")
    return _run("build-model-report.sh", env, "--date", DAY, "--out-dir", out, *args)


def _release(tmp_path: Path, *reports: dict[str, Any], with_index: bool = True) -> dict[str, str]:
    """Return the environment of a release that holds ``reports``."""
    remote = tmp_path / "remote"
    index = None
    names = []
    for report in reports:
        path = save_report(report, remote)
        names.append(path.name)
        index = add_build(index, DAY, index_entry(report, path.read_bytes()))
    if with_index:
        (remote / f"index-{DAY}.json").write_text(json.dumps(index), encoding="utf-8")
        names.append(f"index-{DAY}.json")
    return {
        "FAKE_RELEASES": f"{TAG}\n",
        "FAKE_ASSETS": "\n".join(names),
        "FAKE_REMOTE_DIR": str(remote),
    }


def _out(tmp_path: Path) -> list[str]:
    out = tmp_path / "out"
    return sorted(p.name for p in out.iterdir()) if out.exists() else []


def _name(report: dict[str, Any]) -> str:
    return f"model-report-{DAY}-{report['generated_at'][11:19].replace(':', '')}Z.json"


def test_a_day_with_no_release_builds_a_first_report(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game())
    result = _build(fakes, tmp_path, report, "--publish")
    assert result.returncode == 0, result.stderr
    assert _out(tmp_path) == ["SHA256SUMS", "complete", "entry.json", _name(report)]


def test_the_store_is_upgraded_and_the_starters_read_before_the_build(
    fakes: Path, tmp_path: Path
) -> None:
    assert _build(fakes, tmp_path, model_report(model_game()), "--publish").returncode == 0
    uv = [c for c in _calls(tmp_path) if c.startswith("uv run hockey-model")]
    steps = [c.split()[3] for c in uv]
    assert steps[:3] == ["store", "refresh", "model-report"]
    assert "--starters-only" in uv[1]


def test_a_store_that_the_daily_report_refreshed_is_read_as_it_is(
    fakes: Path, tmp_path: Path
) -> None:
    """Both reports of one run then give the same win chance."""
    marker = tmp_path / "refreshed"
    marker.touch()
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        "--refreshed-marker",
        str(marker),
    )
    assert result.returncode == 0, result.stderr
    assert not any("refresh --starters-only" in c for c in _calls(tmp_path))
    assert not any("store upgrade" in c for c in _calls(tmp_path))


def test_a_missing_marker_file_still_refreshes(fakes: Path, tmp_path: Path) -> None:
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        "--refreshed-marker",
        str(tmp_path / "absent"),
    )
    assert result.returncode == 0, result.stderr
    assert any("refresh --starters-only" in c for c in _calls(tmp_path))


def test_an_unchanged_build_writes_no_complete_marker(fakes: Path, tmp_path: Path) -> None:
    release = _release(tmp_path, model_report(model_game()))
    later = model_report(model_game(), generated_at=LATER)
    result = _build(fakes, tmp_path, later, "--publish", **release)
    assert result.returncode == 0, result.stderr
    assert _out(tmp_path) == []
    assert "unchanged" in result.stderr


def test_a_changed_game_builds_a_new_version(fakes: Path, tmp_path: Path) -> None:
    release = _release(tmp_path, model_report(model_game()))
    later = model_report(model_game(expected_goals=None), generated_at=LATER)
    result = _build(fakes, tmp_path, later, "--publish", **release)
    assert result.returncode == 0, result.stderr
    assert _out(tmp_path) == ["SHA256SUMS", "complete", "entry.json", _name(later)]


@pytest.mark.parametrize("with_index", [True, False])
def test_a_release_with_an_unlisted_file_gets_its_index_rebuilt(
    fakes: Path, tmp_path: Path, with_index: bool
) -> None:
    first = model_report(model_game(1))
    release = _release(tmp_path, first, with_index=with_index)
    # A publish that stopped after the report upload leaves a file that the index lacks.
    second = model_report(model_game(1), model_game(2), generated_at=LATER)
    path = save_report(second, tmp_path / "remote")
    release["FAKE_ASSETS"] += f"\n{path.name}"
    built = model_report(
        model_game(1), model_game(2), generated_at="2026-11-04T22:20:13.000000+00:00"
    )
    result = _build(fakes, tmp_path, built, "--publish", **release)
    assert result.returncode == 0, result.stderr
    assert "::warning::" in result.stderr
    assert _out(tmp_path) == ["SHA256SUMS", "complete", "index-rebuilt.json"]
    rebuilt = json.loads((tmp_path / "out" / "index-rebuilt.json").read_text(encoding="utf-8"))
    assert [b["file"] for b in rebuilt["builds"]] == [_name(first), path.name]


def test_a_release_with_no_asset_builds_a_first_report(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game())
    result = _build(fakes, tmp_path, report, "--publish", FAKE_RELEASES=f"{TAG}\n")
    assert result.returncode == 0, result.stderr
    assert _out(tmp_path) == ["SHA256SUMS", "complete", "entry.json", _name(report)]


def test_a_prepare_that_says_publish_but_writes_nothing_fails(fakes: Path, tmp_path: Path) -> None:
    """No sums with publish true is a lost report, and an unchanged build must not hide it."""
    payload = json.dumps({"publish": True, "reason": "new-game", "file": "x"})
    result = _build(
        fakes, tmp_path, model_report(model_game()), "--publish", FAKE_PREPARE_PAYLOAD=payload
    )
    assert result.returncode == 1
    assert "SHA256SUMS" in result.stderr
    assert _out(tmp_path) == []


def test_a_prepare_that_says_unchanged_writes_no_marker(fakes: Path, tmp_path: Path) -> None:
    payload = json.dumps({"publish": False, "reason": "unchanged", "file": None})
    result = _build(
        fakes, tmp_path, model_report(model_game()), "--publish", FAKE_PREPARE_PAYLOAD=payload
    )
    assert result.returncode == 0, result.stderr
    assert _out(tmp_path) == []


@pytest.mark.parametrize("payload", ["{}", '{"publish": "true", "reason": "x"}', "not json"])
def test_a_prepare_answer_without_a_boolean_publish_fails(
    fakes: Path, tmp_path: Path, payload: str
) -> None:
    result = _build(
        fakes, tmp_path, model_report(model_game()), "--publish", FAKE_PREPARE_PAYLOAD=payload
    )
    assert result.returncode == 1
    assert "model-report-prepare" in result.stderr


def test_the_log_counts_the_games_of_the_build_and_those_left_out(
    fakes: Path, tmp_path: Path
) -> None:
    first = model_report(model_game(1, start_utc=PAST), model_game(2))
    release = _release(tmp_path, first)
    started = model_game(1, start_utc=PAST, made_after_start=True, expected_goals=None)
    later = model_report(started, model_game(2, expected_goals=None), generated_at=LATER)
    result = _build(fakes, tmp_path, later, "--publish", **release)
    assert result.returncode == 0, result.stderr
    assert "1 game(s), 1 left out" in result.stderr


def test_a_dry_run_builds_without_a_release_call(fakes: Path, tmp_path: Path) -> None:
    result = _build(fakes, tmp_path, model_report(model_game()), REPORT_GH_TOKEN="")
    assert result.returncode == 0, result.stderr
    assert "complete" in _out(tmp_path)
    assert not any(c.startswith("gh ") for c in _calls(tmp_path))


def test_only_the_release_calls_see_the_token(fakes: Path, tmp_path: Path) -> None:
    log = tmp_path / "env.log"
    release = _release(tmp_path, model_report(model_game()))
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game(expected_goals=None), generated_at=LATER),
        "--publish",
        FAKE_ENV_LOG=str(log),
        **release,
    )
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    uv = [line for line in lines if line.startswith("uv ")]
    assert uv and all(line == "uv GH_TOKEN=unset REPORT_GH_TOKEN=unset" for line in uv), uv
    gh = [line for line in lines if line.startswith("gh ")]
    assert gh and all("GH_TOKEN=a-token" in line for line in gh), gh


def test_a_marker_of_an_earlier_run_does_not_survive(fakes: Path, tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "complete").touch()
    result = _build(fakes, tmp_path, model_report(model_game()), "--publish", FAKE_BUILD_FAIL="1")
    assert result.returncode == 7
    assert _out(tmp_path) == []


def test_a_report_that_fails_a_check_writes_no_marker(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game(1), model_game(1))
    result = _build(fakes, tmp_path, report, "--publish")
    assert result.returncode != 0
    assert "appears twice" in result.stderr
    assert _out(tmp_path) == []


@pytest.mark.parametrize(
    "failure", [{"FAKE_GH_FAIL": "1"}, {"FAKE_DOWNLOAD_FAIL": "1"}, {"FAKE_DOWNLOAD_EMPTY": "1"}]
)
def test_a_failed_release_read_stops_the_build(
    fakes: Path, tmp_path: Path, failure: dict[str, str]
) -> None:
    release = _release(tmp_path, model_report(model_game()))
    result = _build(fakes, tmp_path, model_report(model_game()), "--publish", **release, **failure)
    assert result.returncode == 1
    assert _out(tmp_path) == []


@pytest.mark.parametrize(("passed", "code"), [(False, 0), (True, 1)])
def test_an_unprepared_day_skips_only_before_the_first_puck_drop(
    fakes: Path, tmp_path: Path, passed: bool, code: int
) -> None:
    # No prepared marker sits next to this store.
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        HOCKEY_MODEL_DB=str(tmp_path / "empty" / "store.db"),
        FAKE_DUE_JSON=due_json(puck_drop_passed=passed),
    )
    assert result.returncode == code, result.stderr
    assert "preparation" in result.stderr
    assert _out(tmp_path) == []


def test_an_unprepared_day_with_a_wrong_feed_date_fails(fakes: Path, tmp_path: Path) -> None:
    """A feed that lists the day under another date drops every game, and a skip would hide it."""
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        HOCKEY_MODEL_DB=str(tmp_path / "empty" / "store.db"),
        FAKE_DUE_JSON=due_json(puck_drop_passed=False, games=0, games_outside_window=2),
    )
    assert result.returncode == 1
    assert "outside" in result.stderr
    assert _out(tmp_path) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"puck_drop_passed": "false"},
        {"games": "0"},
        {"games_outside_window": None},
    ],
)
def test_an_unprepared_day_needs_a_typed_schedule_answer(
    fakes: Path, tmp_path: Path, payload: dict[str, Any]
) -> None:
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        HOCKEY_MODEL_DB=str(tmp_path / "empty" / "store.db"),
        FAKE_DUE_JSON=due_json(**payload),
    )
    assert result.returncode == 1
    assert "report-due payload" in result.stderr


def test_the_skip_of_an_unprepared_day_goes_to_the_step_summary(
    fakes: Path, tmp_path: Path
) -> None:
    summary = tmp_path / "summary.md"
    result = _build(
        fakes,
        tmp_path,
        model_report(model_game()),
        "--publish",
        HOCKEY_MODEL_DB=str(tmp_path / "empty" / "store.db"),
        FAKE_DUE_JSON=due_json(puck_drop_passed=False),
        GITHUB_STEP_SUMMARY=str(summary),
    )
    assert result.returncode == 0, result.stderr
    assert "no preparation for" in summary.read_text(encoding="utf-8")


@pytest.mark.parametrize("extra", [{"HOCKEY_MODEL_DB": ""}, {"REPORT_GH_TOKEN": ""}])
def test_a_missing_setting_exits_2(fakes: Path, tmp_path: Path, extra: dict[str, str]) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env.update(extra)
    result = _run(
        "build-model-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path), "--publish"
    )
    assert result.returncode == 2


@pytest.mark.parametrize(
    "args",
    [("--nope",), ("--date", "2026-02-30", "--out-dir", "x"), ("--date", DAY), ()],
)
def test_a_bad_argument_exits_2(fakes: Path, tmp_path: Path, args: tuple[str, ...]) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("build-model-report.sh", env, *args).returncode == 2


def test_help_prints_the_usage(fakes: Path, tmp_path: Path) -> None:
    result = _run("build-model-report.sh", _env(fakes, tmp_path), "--help")
    assert result.returncode == 0
    assert "Usage: build-model-report.sh" in result.stdout
