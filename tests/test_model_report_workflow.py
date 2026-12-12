"""Tests that the daily-report workflow publishes the model report as designed (#453).

docs/design/model-report.md, "The workflow and its token", gives the rules.
"""

import re
from pathlib import Path

from mutation_copy import require_path
from report_script_support import DAY, _env, _run, store_path, write_backtest_files
from workflow_support import (
    assert_actions_pinned,
    assert_no_run_interpolation,
    job_condition,
    job_text,
)

WORKFLOW = require_path(
    Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily-report.yml"
)


def _job(name: str) -> str:
    return job_text(WORKFLOW.read_text(encoding="utf-8"), name)


def _step(job: str, marker: str) -> str:
    """Return the one step of ``job`` whose text holds ``marker``."""
    steps = re.split(r"^(?=      - )", job, flags=re.MULTILINE)
    (found,) = [step for step in steps if marker in step]
    return found


def test_the_gate_has_its_own_outputs_for_the_model_report() -> None:
    gate = _job("gate")
    for name in ("model_due", "model_publish", "model_day"):
        assert f"{name}: ${{{{ steps.model-gate.outputs.{name} }}}}" in gate
    step = _step(gate, "scripts/model-report-gate.sh")
    assert "id: model-gate" in step
    command = 'bash scripts/gate-outputs.sh model-gate.json --prefix model_ >> "$GITHUB_OUTPUT"'
    assert command in step


def test_a_failed_daily_gate_does_not_stop_the_model_gate() -> None:
    assert "!cancelled()" in _step(_job("gate"), "scripts/model-report-gate.sh")


def test_the_build_runs_when_either_report_is_due() -> None:
    condition = job_condition(WORKFLOW.read_text(encoding="utf-8"), "build")
    assert condition.startswith("!cancelled() &&")
    assert "needs.gate.outputs.due == 'true'" in condition
    assert "needs.gate.outputs.model_due == 'true'" in condition


def test_the_daily_report_is_built_only_when_it_is_due() -> None:
    step = _step(_job("build"), "bash scripts/daily-report.sh")
    assert "needs.gate.outputs.due == 'true'" in step


def test_a_failed_daily_report_does_not_stop_the_model_report() -> None:
    step = _step(_job("build"), "bash scripts/build-model-report.sh")
    assert "!cancelled()" in step
    assert "needs.gate.outputs.model_due == 'true'" in step
    assert "needs.gate.outputs.due ==" not in step
    assert "steps.restore.outputs.cache-matched-key != ''" in step
    # The build job has contents: read, so this token cannot write a release.
    assert "REPORT_GH_TOKEN: ${{ github.token }}" in step


def test_both_reports_of_a_run_read_one_state_of_the_store() -> None:
    build = _job("build")
    for script in ("bash scripts/daily-report.sh", "bash scripts/build-model-report.sh"):
        assert '--refreshed-marker "$RUNNER_TEMP/refreshed"' in _step(build, script)


def test_the_model_report_has_its_own_completion_marker() -> None:
    build = _job("build")
    assert "model_report_complete: ${{ steps.model_state.outputs.model_report_complete }}" in build
    assert '"$RUNNER_TEMP/model-report/complete"' in _step(build, "id: model_state")
    condition = job_condition(WORKFLOW.read_text(encoding="utf-8"), "publish-model-report")
    assert condition == (
        "!cancelled() && needs.gate.outputs.model_publish == 'true' "
        "&& needs.build.outputs.model_report_complete == 'true' "
        "&& github.ref == 'refs/heads/main'"
    )


def test_only_a_run_on_the_default_branch_publishes_the_model_report() -> None:
    """A manual run of a feature branch builds with unreviewed code, and a published file stays."""
    condition = job_condition(WORKFLOW.read_text(encoding="utf-8"), "publish-model-report")
    assert "github.ref == 'refs/heads/main'" in condition


def test_the_daily_publish_does_not_wait_for_the_model_report() -> None:
    condition = job_condition(WORKFLOW.read_text(encoding="utf-8"), "publish")
    assert "model" not in condition


def test_the_job_with_the_write_token_runs_no_package_code() -> None:
    job = _job("publish-model-report")
    assert "contents: write" in job
    assert "setup-uv" not in job
    assert "uv " not in job
    step = _step(job, "bash scripts/publish-model-report.sh")
    assert "GH_TOKEN: ${{ github.token }}" in step
    assert job.count("GH_TOKEN") == 1


def test_only_the_two_publish_jobs_can_write() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    writers = [
        name
        for name in ("gate", "build", "publish", "publish-model-report")
        if "contents: write" in job_text(text, name)
    ]
    assert writers == ["publish", "publish-model-report"]


def test_one_model_publish_runs_at_a_time_in_a_group_of_its_own() -> None:
    """GitHub keeps one waiting job per group, so a shared group would cancel a daily publish."""
    job = _job("publish-model-report")
    assert "group: hockey-model-model-publish-${{ needs.gate.outputs.model_day }}" in job
    assert "cancel-in-progress: false" in job


def test_every_action_is_pinned_and_no_run_line_interpolates() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert_actions_pinned(text)
    assert_no_run_interpolation(text)


def test_the_daily_report_marks_the_store_as_refreshed(fakes: Path, tmp_path: Path) -> None:
    store = store_path(tmp_path)
    store.parent.mkdir()
    (store.parent / f"prepared-{DAY}").touch()
    write_backtest_files(store.parent)
    marker = tmp_path / "refreshed"
    marker.touch()
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store))
    args = ("--date", DAY, "--out-dir", str(tmp_path / "out"), "--refreshed-marker", str(marker))
    result = _run("daily-report.sh", env, *args)
    assert result.returncode == 0, result.stderr
    assert marker.exists()


def test_a_daily_report_that_fails_before_the_refresh_leaves_no_marker(
    fakes: Path, tmp_path: Path
) -> None:
    store = store_path(tmp_path)
    store.parent.mkdir()
    (store.parent / f"prepared-{DAY}").touch()
    write_backtest_files(store.parent)
    marker = tmp_path / "refreshed"
    marker.touch()
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store), FAKE_UPGRADE_FAIL="1")
    args = ("--date", DAY, "--out-dir", str(tmp_path / "out"), "--refreshed-marker", str(marker))
    assert _run("daily-report.sh", env, *args).returncode != 0
    assert not marker.exists()
