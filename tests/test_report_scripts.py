"""Tests for the report gate, the prepare script, and the daily report script."""

import json
import os
from pathlib import Path

import pytest
from mutation_copy import require_path
from report_script_support import (
    DAY,
    LIVE,
    STARTED,
    TAG,
    _calls,
    _env,
    _run,
    due_json,
    store_path,
)

require_path(Path(__file__).resolve().parents[1] / "scripts")
# --- gate ---------------------------------------------------------------------


def test_gate_due_and_not_published_publishes(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": True,
        "publish": True,
        "tag": TAG,
        "reason": "due",
        "date": DAY,
    }


@pytest.mark.parametrize("bad", ["", "20261031", "2026-W44-6", "2026-02-30", "0000-01-01"])
def test_gate_refuses_an_invalid_date(fakes: Path, tmp_path: Path, bad: str) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--date", bad)
    assert result.returncode == 2
    assert "not a real date YYYY-MM-DD" in result.stderr
    assert _calls(tmp_path) == []


def test_gate_skips_a_day_that_is_already_published(fakes: Path, tmp_path: Path) -> None:
    # After the puck drop, a published day is skipped and never replaced.
    env = _env(
        fakes,
        tmp_path,
        FAKE_DUE_JSON=due_json(due=False),
        FAKE_RELEASES=f"reports-2026-11-03\n{TAG}\n",
    )
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": False,
        "publish": False,
        "tag": TAG,
        "reason": "already-published",
        "date": DAY,
    }


def test_gate_replaces_a_published_day_before_the_puck_drop(fakes: Path, tmp_path: Path) -> None:
    due = due_json()
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due, FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": True,
        "publish": True,
        "tag": TAG,
        "reason": "replace",
        "date": DAY,
    }


# --- gate: a manual prepare waits (#295) --------------------------------------


_PREPARE_WORKFLOW = ".github/workflows/daily-prepare.yml"


def _manual_prepare(*runs: tuple[str, str]) -> str:
    """Return a run list payload. Each pair is the workflow path and the event."""
    rows = [{"id": 2000 + n, "path": path, "event": event} for n, (path, event) in enumerate(runs)]
    return json.dumps({"workflow_runs": rows})


def _a_manual_prepare() -> str:
    """Return the run list payload of one waiting manual daily-prepare run."""
    return _manual_prepare((_PREPARE_WORKFLOW, "workflow_dispatch"))


def test_gate_stands_aside_a_replace_while_a_manual_prepare_waits(
    fakes: Path, tmp_path: Path
) -> None:
    """The build would take the one waiting slot of the store group, and the manual run is lost."""
    env = _env(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_RUNS_JSON=_a_manual_prepare(),
    )
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": False,
        "publish": False,
        "tag": TAG,
        "reason": "manual-wait",
        "date": DAY,
    }
    assert "::warning::report-gate: a manual daily-prepare run waits or runs" in result.stderr
    assert "#295" in result.stderr


def test_gate_replaces_a_published_day_when_no_manual_prepare_waits(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["reason"] == "replace"


def test_gate_keeps_a_due_run_when_a_manual_prepare_waits(fakes: Path, tmp_path: Path) -> None:
    """A day with no release stands aside for nothing, because that would lose the report."""
    env = _env(
        fakes,
        tmp_path,
        FAKE_RUNS_JSON=_a_manual_prepare(),
    )
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["reason"] == "due"
    assert "manual-wait" not in result.stdout


def test_gate_does_not_ask_about_a_manual_prepare_on_an_already_published_day(
    fakes: Path, tmp_path: Path
) -> None:
    """The run builds nothing, so it takes no slot, and it needs no lookup."""
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due_json(due=False), FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert json.loads(result.stdout)["reason"] == "already-published"
    assert not any("workflow_dispatch" in line for line in _calls(tmp_path))


def test_gate_fails_when_the_manual_prepare_lookup_fails(fakes: Path, tmp_path: Path) -> None:
    """A wrong `no` cancels the manual run, so a failed lookup stops this run instead."""
    env = _env(fakes, tmp_path, FAKE_RELEASES=f"{TAG}\n", FAKE_RUNS_FAIL="1")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "the manual prepare lookup failed" in result.stderr
    assert "cannot read the in_progress workflow runs" in result.stderr


def test_gate_forced_run_does_not_replace_a_published_day(fakes: Path, tmp_path: Path) -> None:
    due = due_json()
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due, FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY, "--force")
    assert json.loads(result.stdout)["reason"] == "already-published"


@pytest.mark.parametrize(
    ("puck_drop_passed", "margin_args"),
    [(True, []), (False, ["--margin-seconds", "600"])],
    ids=["after-the-puck-drop", "inside-the-margin"],
)
def test_gate_publishes_the_first_report_of_a_day_late_and_warns(
    fakes: Path, tmp_path: Path, puck_drop_passed: bool, margin_args: list[str]
) -> None:
    due = due_json(
        due=False,
        first_puck_drop_utc="2026-11-05T00:00:00Z",
        puck_drop_passed=puck_drop_passed,
    )
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due)
    result = _run("report-gate.sh", env, "--date", DAY, *margin_args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": True,
        "publish": True,
        "tag": TAG,
        "reason": "late",
        "date": DAY,
    }
    assert "gh api --include" in "\n".join(_calls(tmp_path))
    assert "::warning::" in result.stderr
    assert "has passed or is less than" in result.stderr
    assert "2026-11-05T00:00:00Z" in result.stderr


def test_gate_after_the_puck_drop_skips_a_day_already_published(
    fakes: Path, tmp_path: Path
) -> None:
    due = due_json(due=False)
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due, FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert json.loads(result.stdout)["reason"] == "already-published"
    assert "::warning::" not in result.stderr


def test_gate_without_a_date_lets_report_due_pick_the_game_day(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path))
    assert result.returncode == 0, result.stderr
    assert any("uv run hockey-model report-due" in line for line in _calls(tmp_path))
    assert json.loads(result.stdout)["date"] == DAY


def test_gate_forwards_force(fakes: Path, tmp_path: Path) -> None:
    _run("report-gate.sh", _env(fakes, tmp_path), "--date", DAY, "--force")
    assert any(
        f"uv run hockey-model report-due --date {DAY} --force" in line for line in _calls(tmp_path)
    )


def test_gate_forwards_the_margin_so_a_late_run_is_not_due(fakes: Path, tmp_path: Path) -> None:
    _run("report-gate.sh", _env(fakes, tmp_path), "--date", DAY, "--margin-seconds", "600")
    assert any("--margin-seconds 600" in line for line in _calls(tmp_path))


def test_gate_rejects_a_margin_that_is_not_whole_seconds(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--margin-seconds", "10m")
    assert result.returncode == 2
    assert "--margin-seconds needs whole seconds" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "tomorrow",
        "2026-11-22T18:00:00",
        "2026-11-22 18:00:00Z",
        # A day that no calendar holds matches the shape, so the check reads the meaning.
        "2026-02-30T00:00:00Z",
        "2026-13-01T00:00:00Z",
        "2026-99-99T99:99:99Z",
    ],
)
def test_gate_refuses_a_prepare_end_that_is_not_an_iso_instant(
    fakes: Path, tmp_path: Path, value: str
) -> None:
    """A value that prep-running.sh cannot write is refused before the store is touched.

    report-due stops on the same value with its own error, but only after the workflow has
    paid for a runner and a store checkout. The argument check answers first, with exit 2.
    """
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--prep-ends", value)
    assert result.returncode == 2
    assert "is not a real ISO 8601 UTC instant" in result.stderr
    assert result.stdout == ""
    assert not any("report-due" in line for line in _calls(tmp_path))


@pytest.mark.parametrize(
    "value", ["2026-11-22T18:00:00Z", "2026-01-01T00:00:00Z", "2028-02-29T23:59:59Z"]
)
def test_gate_accepts_a_prepare_end_that_a_calendar_holds(
    fakes: Path, tmp_path: Path, value: str
) -> None:
    """A leap day is a real instant, so the meaning check must not refuse the shape."""
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--prep-ends", value)
    assert any(f"--prep-ends {value}" in line for line in _calls(tmp_path))
    assert "is not a real ISO 8601 UTC instant" not in result.stderr


def test_gate_dry_run_builds_a_published_day_without_a_release_lookup(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, FAKE_RELEASES=f"{TAG}\n")
    result = _run("report-gate.sh", env, "--date", DAY, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": True,
        "publish": False,
        "tag": TAG,
        "reason": "dry-run",
        "date": DAY,
    }
    assert any(
        f"uv run hockey-model report-due --date {DAY} --force" in line for line in _calls(tmp_path)
    )
    assert not any(line.startswith("gh ") for line in _calls(tmp_path))


def test_gate_dry_run_still_skips_a_day_that_is_not_due(fakes: Path, tmp_path: Path) -> None:
    due = due_json(due=False)
    result = _run(
        "report-gate.sh", _env(fakes, tmp_path, FAKE_DUE_JSON=due), "--date", DAY, "--dry-run"
    )
    assert json.loads(result.stdout)["reason"] == "dry-run"


def test_gate_fails_when_the_release_lookup_fails_for_another_reason(
    fakes: Path, tmp_path: Path
) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path, FAKE_GH_FAIL="1"), "--date", DAY)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "auth failed" in result.stderr


def test_gate_does_not_read_a_hidden_repository_as_an_unpublished_day(
    fakes: Path, tmp_path: Path
) -> None:
    """GitHub answers 404 for a repository the token cannot see, so the gate must stop."""
    env = _env(fakes, tmp_path, FAKE_NO_REPO="1")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "cannot see this repository" in result.stderr


@pytest.mark.parametrize(
    "bad",
    [
        {"due": "yes", "tag": TAG, "date": DAY, "games": 3, "games_outside_window": 0},
        {"due": True, "tag": TAG, "date": DAY, "games": 3},
    ],
)
def test_gate_fails_on_a_payload_without_the_gate_fields(
    fakes: Path, tmp_path: Path, bad: dict[str, object]
) -> None:
    """A missing field must stop the gate, because a default could hide the state it refuses."""
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=json.dumps(bad))
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "lacks due, tag, games, date, games_outside_window" in result.stderr


def test_gate_fails_on_a_payload_without_the_first_puck_drop(fakes: Path, tmp_path: Path) -> None:
    """The late-run warning names the puck drop, so a payload without it must stop the gate."""
    payload = json.loads(due_json())
    del payload["first_puck_drop_utc"]
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=json.dumps(payload))
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "first_puck_drop_utc" in result.stderr


def test_a_replace_run_carries_the_token_into_the_manual_prepare_lookup(
    fakes: Path, tmp_path: Path
) -> None:
    """The lookup is a gh call, and the top of the script unsets the token for every other one.

    A replace run is the normal case once a day is published, and it runs every hour until
    puck drop. Without the token the lookup exits 2, so the gate failed red instead of
    standing aside (#295).
    """
    log = tmp_path / "env.log"
    env = _env(
        fakes,
        tmp_path,
        FAKE_ENV_LOG=str(log),
        GH_TOKEN="a-token",
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_RUNS_JSON=_a_manual_prepare(),
    )
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["reason"] == "manual-wait"
    gh_calls = [
        line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("gh ")
    ]
    assert gh_calls, "the gate made no gh call"
    assert all(" GH_TOKEN=a-token " in line for line in gh_calls), gh_calls


def test_gate_decision_calls_carry_no_token(fakes: Path, tmp_path: Path) -> None:
    """The gate reads the schedule and the decision in Python, so it carries no token.

    The release lookup is the one call that needs the token, and it is a gh call. Every uv
    call makes an HTTP read of its own, so it must not see the token. The script unsets
    GH_TOKEN once at the top and re-exports it for the release read only (#313).
    """
    log = tmp_path / "env.log"
    env = _env(fakes, tmp_path, FAKE_ENV_LOG=str(log), GH_TOKEN="a-token")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    calls = [line for line in lines if line.startswith("uv ")]
    assert len(calls) == 3, calls
    assert all(" GH_TOKEN=unset REPORT_GH_TOKEN=unset" in line for line in calls), calls
    gh_calls = [line for line in lines if line.startswith("gh ")]
    assert gh_calls, lines
    assert all(" GH_TOKEN=a-token " in line for line in gh_calls), gh_calls


def test_gate_decision_calls_carry_no_report_token(fakes: Path, tmp_path: Path) -> None:
    """The report workflow sets REPORT_GH_TOKEN on its build step, so a uv call must drop it.

    A gate step that inherits the variable from a parent step would hand the token to the
    schedule read and the decision call, and neither needs one (#313).
    """
    log = tmp_path / "env.log"
    env = _env(fakes, tmp_path, FAKE_ENV_LOG=str(log), REPORT_GH_TOKEN="a-token")
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    calls = [
        line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("uv ")
    ]
    assert len(calls) == 3, calls
    assert all(" REPORT_GH_TOKEN=unset" in line for line in calls), calls


def test_gate_refuses_a_feed_whose_games_fall_outside_the_window(
    fakes: Path, tmp_path: Path
) -> None:
    """The gate and the alert must agree that a wrong-date feed is not an off day."""
    wrong = due_json(games=0, games_outside_window=3)
    result = _run("report-gate.sh", _env(fakes, tmp_path, FAKE_DUE_JSON=wrong), "--date", DAY)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "no game inside its window" in result.stderr
    assert "3 game(s) outside it" in result.stderr


def test_gate_warns_about_a_partial_day_and_still_decides(fakes: Path, tmp_path: Path) -> None:
    """Rows outside the window are dropped even when some games remain, so the gate says so."""
    partial = due_json(games_outside_window=2)
    result = _run("report-gate.sh", _env(fakes, tmp_path, FAKE_DUE_JSON=partial), "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert "drops 2 feed game(s)" in result.stderr
    assert json.loads(result.stdout)["tag"] == TAG


def test_gate_publishes_nothing_for_an_empty_schedule(fakes: Path, tmp_path: Path) -> None:
    # An empty schedule can be a failed feed read, so it must not make a permanent release.
    empty = due_json(games=0)
    result = _run("report-gate.sh", _env(fakes, tmp_path, FAKE_DUE_JSON=empty), "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "due": False,
        "publish": False,
        "tag": TAG,
        "reason": "no-games",
        "date": DAY,
    }
    assert "::warning::" in result.stderr
    assert not any(line.startswith("gh ") for line in _calls(tmp_path))


def test_gate_names_a_failed_report_due_call(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path, FAKE_UV_FAIL="1"), "--date", DAY)
    assert result.returncode == 1
    assert "report-due failed" in result.stderr


def test_gate_skips_a_due_run_that_a_prepare_would_hold_past_the_puck_drop(
    fakes: Path, tmp_path: Path
) -> None:
    """The window of the prepare that holds the group reaches the puck drop, so the run waits."""
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due_json(prep_blocks_report=True))
    result = _run("report-gate.sh", env, "--date", DAY, "--prep-ends", STARTED)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["due"] is False
    assert payload["reason"] == "prepare-wait"
    assert (
        "::warning::report-gate: a daily-prepare run holds the hockey-model-store" in result.stderr
    )
    assert "after the puck drop" in result.stderr
    # The gate must not read the release, because the run builds nothing.
    assert not any(line.startswith("gh ") for line in _calls(tmp_path))


def test_gate_passes_the_prepare_start_to_report_due(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path)
    result = _run("report-gate.sh", env, "--date", DAY, "--prep-ends", STARTED)
    assert result.returncode == 0, result.stderr
    assert f"--prep-ends {STARTED}" in _calls(tmp_path)[0]


def test_gate_refuses_a_prepare_start_with_no_value(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--date", DAY, "--prep-ends")
    assert result.returncode == 2
    assert "--prep-ends needs an ISO instant" in result.stderr


def test_gate_decides_when_no_prepare_run_holds_the_group(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due_json(prep_blocks_report=False))
    result = _run("report-gate.sh", env, "--date", DAY, "--prep-ends", STARTED)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["due"] is True


def test_gate_does_not_skip_a_forced_run_that_would_wait(fakes: Path, tmp_path: Path) -> None:
    # A forced run is the operator's call. It still queues, and the gate says so, but it runs.
    env = _env(fakes, tmp_path, FAKE_DUE_JSON=due_json(prep_blocks_report=True))
    result = _run("report-gate.sh", env, "--date", DAY, "--force", "--prep-ends", STARTED)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["due"] is True


def test_gate_rejects_an_unknown_argument(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--bogus")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_gate_help_names_every_option(fakes: Path, tmp_path: Path) -> None:
    result = _run("report-gate.sh", _env(fakes, tmp_path), "--help")
    assert result.returncode == 0
    assert "--date" in result.stdout and "--force" in result.stdout
    assert "set -euo" not in result.stdout


# --- prepare and daily run ----------------------------------------------------


def test_prepare_needs_the_store_path(fakes: Path, tmp_path: Path) -> None:
    result = _run("daily-prepare.sh", _env(fakes, tmp_path), "--date", DAY)
    assert result.returncode == 2
    assert "HOCKEY_MODEL_DB" in result.stderr


def test_prepare_backfills_until_the_marker_exists(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    first = _run("daily-prepare.sh", env, "--date", DAY)
    assert first.returncode == 0, first.stderr
    assert "backfilling from 2014-10-01" in first.stderr
    assert (tmp_path / "store" / "store.db.backfilled").exists()

    _run("daily-prepare.sh", env, "--date", DAY)
    refreshes = [line for line in _calls(tmp_path) if "refresh" in line]
    assert refreshes == [
        "uv run hockey-model refresh --backfill-from 2014-10-01 --budget-seconds 1800",
        "uv run hockey-model refresh --events-budget-seconds 120",
    ]


def test_prepare_exits_75_and_writes_no_marker_when_the_backfill_stops(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(
        fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), FAKE_BACKFILL_COMPLETE="false"
    )
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 75, result.stderr
    assert "run it again" in result.stderr
    assert not (tmp_path / "store" / "store.db.backfilled").exists()
    assert not any("backtest" in line for line in _calls(tmp_path))


def test_prepare_prints_the_refresh_report_when_the_refresh_fails(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), FAKE_REFRESH_FAIL="1")
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "boom" in result.stdout
    assert not (tmp_path / "store" / "store.db.backfilled").exists()


BAD_DAYS = [
    "../2026-11-04",
    "2026-13-45",
    "2026-02-30",
    "2025-02-29",
    "2026-00-10",
    "2026-4-5",
    "0000-01-01",
    "0000-02-29",
]


@pytest.mark.parametrize("bad", BAD_DAYS)
def test_prepare_refuses_a_date_that_is_not_a_real_date(
    fakes: Path, tmp_path: Path, bad: str
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    result = _run("daily-prepare.sh", env, "--date", bad)
    assert result.returncode == 2
    assert "not a real date" in result.stderr
    assert _calls(tmp_path) == []


@pytest.mark.parametrize("bad", BAD_DAYS)
def test_report_refuses_a_date_that_is_not_a_real_date(
    fakes: Path, tmp_path: Path, bad: str
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    result = _run("daily-report.sh", env, "--date", bad, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 2
    assert "not a real date" in result.stderr
    assert _calls(tmp_path) == []


@pytest.mark.parametrize("good", ["2024-02-29", "2000-02-29", "2026-12-31", "2026-11-05"])
def test_prepare_accepts_a_real_date(fakes: Path, tmp_path: Path, good: str) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("daily-prepare.sh", env, "--date", good).returncode == 0


def test_prepare_passes_the_budget_from_the_environment(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), BACKFILL_BUDGET_S="60")
    _run("daily-prepare.sh", env, "--date", DAY)
    assert "uv run hockey-model refresh --backfill-from 2014-10-01 --budget-seconds 60" in _calls(
        tmp_path
    )


def test_prepare_passes_the_events_budget_from_the_environment(fakes: Path, tmp_path: Path) -> None:
    """A run after the marker reads the event backlog for the seconds that the environment names."""
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    (store_dir / "store.db.backfilled").touch()
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), EVENTS_BUDGET_S="45")
    _run("daily-prepare.sh", env, "--date", DAY)
    assert "uv run hockey-model refresh --events-budget-seconds 45" in _calls(tmp_path)


def test_prepare_writes_the_backtest_and_the_marker_and_drops_old_days(
    fakes: Path, tmp_path: Path
) -> None:
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    (store_dir / "store.db.backfilled").touch()
    (store_dir / "prepared-2026-11-03").touch()
    (store_dir / "backtest-2026-11-03.json").write_text("{}", encoding="utf-8")
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in store_dir.iterdir()) == [
        f"backtest-{DAY}.json",
        f"backtest-games-{DAY}.csv",
        f"prepared-{DAY}",
        "store.db.backfilled",
    ]
    expected = "uv run hockey-model fit --features xg_form,rest --label live"
    assert any(expected in line for line in _calls(tmp_path))


def test_prepare_fits_on_the_features_the_backtest_kept(fakes: Path, tmp_path: Path) -> None:
    """The served fit uses live_features, so a vetoed candidate never reaches the report."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["FAKE_BACKTEST_JSON"] = json.dumps({"live_features": ["rest"], "tested_features": LIVE})
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    fits = [line for line in _calls(tmp_path) if "hockey-model fit" in line]
    assert fits == ["uv run hockey-model fit --features rest --label live --workers 4"]


def test_prepare_fits_the_elo_alone_when_the_joint_test_failed(fakes: Path, tmp_path: Path) -> None:
    """An empty live_features list is the raw Elo: the fit command gets an empty value."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["FAKE_BACKTEST_JSON"] = json.dumps({"live_features": []})
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 0
    fits = [line for line in _calls(tmp_path) if "hockey-model fit" in line]
    assert fits == ["uv run hockey-model fit --features  --label live --workers 4"]
    assert "the fit is the Elo alone" in result.stderr


def test_prepare_stops_when_the_backtest_names_no_live_features(
    fakes: Path, tmp_path: Path
) -> None:
    """A report without live_features is an error, not a fit on a guess."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["FAKE_BACKTEST_JSON"] = "{}"
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "no live_features list" in result.stderr
    assert not any("hockey-model fit" in line for line in _calls(tmp_path))
    assert not (tmp_path / "store" / f"prepared-{DAY}").exists()


def test_prepare_stops_at_a_failed_refresh(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    failing = fakes / "uv"
    failing.write_text(
        '#!/usr/bin/env bash\necho "uv $*" >> "$FAKE_CALLS"\n'
        'if [[ "$*" == *refresh* ]]; then exit 1; fi\nexit 0\n',
        encoding="utf-8",
    )
    failing.chmod(0o755)
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert not any("fit" in line for line in _calls(tmp_path))
    assert not (tmp_path / "store" / "store.db.backfilled").exists()
    assert not (tmp_path / "store" / f"prepared-{DAY}").exists()


def test_daily_run_needs_the_store_path(fakes: Path, tmp_path: Path) -> None:
    result = _run("daily-report.sh", _env(fakes, tmp_path), "--date", DAY, "--out-dir", "x")
    assert result.returncode == 2
    assert "HOCKEY_MODEL_DB" in result.stderr


def test_daily_run_needs_a_date(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    result = _run("daily-report.sh", env, "--out-dir", "x")
    assert result.returncode == 2
    assert "--date and --out-dir are required" in result.stderr


def test_daily_run_after_the_morning_refreshes_only_the_starters(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    (tmp_path / "calls.log").unlink()
    out = tmp_path / "out"
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out))
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    assert calls[0] == "uv run hockey-model store upgrade"
    assert calls[1] == "uv run hockey-model refresh --starters-only"
    assert not any(" hockey-model fit" in line or " backtest " in line for line in calls)
    assert (out / f"backtest-{DAY}.json").exists()
    assert (out / f"backtest-games-{DAY}.csv").exists()


def test_daily_run_without_the_morning_fails_and_runs_nothing(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    out = tmp_path / "out"
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out))
    assert result.returncode == 1
    assert f"no preparation for {DAY}" in result.stderr
    assert f"daily-prepare workflow with date {DAY}" in result.stderr
    assert "came back from the cache" in result.stderr
    assert not any(" refresh " in line or " daily " in line for line in _calls(tmp_path))
    assert not (out / f"backtest-{DAY}.json").exists()


def test_daily_run_skips_with_a_notice_before_the_first_puck_drop(
    fakes: Path, tmp_path: Path
) -> None:
    # The next hourly prepare can still make the marker, so a missing marker is not an error.
    env = _env(
        fakes,
        tmp_path,
        HOCKEY_MODEL_DB=str(store_path(tmp_path)),
        FAKE_DUE_JSON=due_json(puck_drop_passed=False),
    )
    out = tmp_path / "out"
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out))
    assert result.returncode == 0, result.stderr
    assert "::notice::" in result.stderr
    assert f"no preparation for {DAY} yet" in result.stderr
    assert "first puck drop is still ahead" in result.stderr
    assert not any(" refresh " in line or " daily " in line for line in _calls(tmp_path))
    assert not (out / "complete").exists()


def test_prepare_and_daily_help_document_the_split(fakes: Path, tmp_path: Path) -> None:
    prepare = _run("daily-prepare.sh", _env(fakes, tmp_path), "--help")
    daily = _run("daily-report.sh", _env(fakes, tmp_path), "--help")
    assert prepare.returncode == daily.returncode == 0
    assert "resumes on the next run" in prepare.stdout
    assert "daily-prepare workflow" in daily.stdout


def test_prepare_stops_when_live_features_holds_a_value_that_is_not_a_name(
    fakes: Path, tmp_path: Path
) -> None:
    """A null in the list would vanish in a join and change the feature set."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["FAKE_BACKTEST_JSON"] = json.dumps({"live_features": [None, "rest"]})
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "no live_features list of names" in result.stderr
    assert not any("hockey-model fit" in line for line in _calls(tmp_path))


def test_prepare_stops_when_live_features_is_an_object_of_names(
    fakes: Path, tmp_path: Path
) -> None:
    """An object of strings would iterate as a list of names, so only an array may pass."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["FAKE_BACKTEST_JSON"] = json.dumps({"live_features": {"a": "rest"}})
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert "no live_features list of names" in result.stderr
    assert not any("hockey-model fit" in line for line in _calls(tmp_path))


@pytest.mark.parametrize(
    ("script", "flag", "message"),
    [
        ("daily-prepare.sh", "--date", "--date needs a value"),
        ("daily-report.sh", "--date", "--date needs a value"),
        ("daily-report.sh", "--out-dir", "--out-dir needs a directory"),
        ("publish-daily-report.sh", "--date", "--date needs a value"),
        ("publish-daily-report.sh", "--report-dir", "--report-dir needs a directory"),
    ],
)
def test_a_flag_without_its_value_is_a_usage_error(
    fakes: Path, tmp_path: Path, script: str, flag: str, message: str
) -> None:
    """The check is explicit, so the semgrep bash parser reads the script, and the exit is 2."""
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    result = _run(script, env, flag)
    assert result.returncode == 2
    assert message in result.stderr
    assert script.removesuffix(".sh") in result.stderr


def _slow_uv(fakes: Path, tmp_path: Path) -> Path:
    """Put a `uv` ahead of the fake one that waits one second, so a zero budget is exceeded."""
    slow = tmp_path / "slow-bin"
    slow.mkdir()
    (slow / "uv").write_text(
        f'#!/usr/bin/env bash\nsleep 1\nexec "{fakes / "uv"}" "$@"\n', encoding="utf-8"
    )
    (slow / "uv").chmod(0o755)
    return slow


def test_daily_run_logs_the_start_and_end_of_each_step(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 0, result.stderr
    for step in ("upgrade", "refresh", "predict"):
        assert f"progress daily-report {step} start elapsed=0.0s" in result.stderr
        assert f"progress daily-report {step} end elapsed=" in result.stderr
    assert "daily-report: total " in result.stderr


def test_daily_run_fails_loudly_when_the_report_passes_the_budget(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), REPORT_BUDGET_S="0")
    env["PATH"] = f"{_slow_uv(fakes, tmp_path)}{os.pathsep}{env['PATH']}"
    assert _run("daily-prepare.sh", env | {"REPORT_BUDGET_S": "600"}, "--date", DAY).returncode == 0
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 1
    assert "over the 0s budget" in result.stderr
    assert "REPORT_BUDGET_S" in result.stderr


@pytest.mark.parametrize("bad", ["ten", "-5", "1.5"])
def test_daily_run_refuses_a_budget_that_is_not_whole_seconds(
    fakes: Path, tmp_path: Path, bad: str
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), REPORT_BUDGET_S=bad)
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 2
    assert "REPORT_BUDGET_S must be whole seconds" in result.stderr
    assert _calls(tmp_path) == []


def test_a_failed_step_names_itself_and_stops_the_run(fakes: Path, tmp_path: Path) -> None:
    failing = tmp_path / "failing-bin"
    failing.mkdir()
    (failing / "uv").write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"refresh --starters-only"* ]]; then exit 3; fi\n'
        f'exec "{fakes / "uv"}" "$@"\n',
        encoding="utf-8",
    )
    (failing / "uv").chmod(0o755)
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["PATH"] = f"{failing}{os.pathsep}{env['PATH']}"
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 3
    assert "progress daily-report refresh stop elapsed=" in result.stderr
    assert "reason=exit code 3" in result.stderr
    assert not (tmp_path / "out" / f"backtest-{DAY}.json").exists()


def test_a_complete_report_writes_the_marker(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    out = tmp_path / "out"
    assert _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out)).returncode == 0
    assert (out / "complete").is_file()


def test_a_report_cut_short_writes_no_marker(fakes: Path, tmp_path: Path) -> None:
    failing = tmp_path / "predict-bin"
    failing.mkdir()
    (failing / "uv").write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"hockey-model daily"* ]]; then exit 4; fi\n'
        f'exec "{fakes / "uv"}" "$@"\n',
        encoding="utf-8",
    )
    (failing / "uv").chmod(0o755)
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    env["PATH"] = f"{failing}{os.pathsep}{env['PATH']}"
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    out = tmp_path / "out"
    assert _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out)).returncode == 4
    assert not (out / "complete").exists()


def test_a_rerun_clears_the_previous_marker_before_it_writes(fakes: Path, tmp_path: Path) -> None:
    failing = tmp_path / "rerun-bin"
    failing.mkdir()
    (failing / "uv").write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"hockey-model daily"* ]]; then exit 4; fi\n'
        f'exec "{fakes / "uv"}" "$@"\n',
        encoding="utf-8",
    )
    (failing / "uv").chmod(0o755)
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)))
    assert _run("daily-prepare.sh", env, "--date", DAY).returncode == 0
    out = tmp_path / "out"
    assert _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out)).returncode == 0
    assert (out / "complete").is_file()
    env["PATH"] = f"{failing}{os.pathsep}{env['PATH']}"
    assert _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(out)).returncode == 4
    assert not (out / "complete").exists()


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("fail", "report-decide failed"),
        ("empty", "report-decide payload lacks"),
        ("partial", "report-decide payload lacks"),
    ],
)
def test_gate_stops_when_the_decision_step_fails_or_prints_a_bad_payload(
    fakes: Path, tmp_path: Path, mode: str, message: str
) -> None:
    env = _env(fakes, tmp_path, FAKE_DECIDE_MODE=mode)
    result = _run("report-gate.sh", env, "--date", DAY)
    assert result.returncode == 1
    assert message in result.stderr
    assert result.stdout == ""


def test_daily_run_refuses_a_puck_drop_field_that_is_not_a_boolean(
    fakes: Path, tmp_path: Path
) -> None:
    # A string "true" would otherwise skip the run, so the payload shape is checked first.
    env = _env(
        fakes,
        tmp_path,
        HOCKEY_MODEL_DB=str(store_path(tmp_path)),
        FAKE_DUE_JSON=due_json(puck_drop_passed="false"),
    )
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 1
    assert "puck_drop_passed" in result.stderr


def test_daily_run_fails_when_report_due_fails_without_a_marker(
    fakes: Path, tmp_path: Path
) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), FAKE_UV_FAIL="1")
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 1
    assert "report-due failed" in result.stderr


def test_daily_run_skip_adds_its_notice_to_the_step_summary(fakes: Path, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    env = _env(
        fakes,
        tmp_path,
        HOCKEY_MODEL_DB=str(store_path(tmp_path)),
        GITHUB_STEP_SUMMARY=str(summary),
        FAKE_DUE_JSON=due_json(puck_drop_passed=False),
    )
    result = _run("daily-report.sh", env, "--date", DAY, "--out-dir", str(tmp_path / "out"))
    assert result.returncode == 0, result.stderr
    assert "This run skips;" in summary.read_text(encoding="utf-8")
