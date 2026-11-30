"""Tests for .github/workflows/publish-pbp.yml: its group, its token, and its steps (#391)."""

import re
from pathlib import Path

from mutation_copy import require_path
from workflow_support import job_text

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = require_path(ROOT / ".github" / "workflows" / "publish-pbp.yml")
JOB = "publish-the-named-games"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_group_is_one_season_and_never_cancels() -> None:
    """The index is a read-modify-write of one asset, so two publishes must never overlap."""
    text = _text()
    assert "group: hockey-model-pbp-${{ inputs.season }}" in text
    assert "cancel-in-progress: false" in text


def test_the_group_is_on_the_workflow_and_not_on_a_job() -> None:
    """A job-level group would let a second job of the run start before the first finishes."""
    text = _text()
    assert re.search(r"^concurrency:$", text, re.MULTILINE)
    assert "concurrency" not in job_text(text, JOB)


def test_the_season_comes_from_a_dispatch_input_that_the_group_reads() -> None:
    """The group names a season, so an input that the group cannot read names no group."""
    text = _text()
    assert "workflow_dispatch:" in text
    assert "season:" in text
    assert "required: true" in text


def test_every_release_call_gets_the_token_and_that_step_runs_the_script() -> None:
    """The script reads GH_TOKEN once and gives it to the release calls alone (#313)."""
    job = job_text(_text(), JOB)
    assert "GH_TOKEN: ${{ secrets.PBP_RELEASE_TOKEN }}" in job


def test_the_reconcile_step_gets_no_token() -> None:
    """store reconcile runs package code, so a token on its step would reach that code."""
    job = job_text(_text(), JOB)
    reconcile = job.split("- name: Reconcile each game", 1)[1].split("- name:", 1)[0]
    assert "GH_TOKEN" not in reconcile
    assert "store reconcile --game" in reconcile


def test_the_workflow_runs_reconcile_before_it_publishes() -> None:
    job = job_text(_text(), JOB)
    assert "store reconcile" in job
    assert "scripts/publish-pbp.sh" in job
    assert job.index("store reconcile") < job.index("scripts/publish-pbp.sh")


def test_one_list_drives_both_steps() -> None:
    """A run must publish the games that it reconciled, so one read of the input feeds both."""
    job = job_text(_text(), JOB)
    assert job.count('--input "$GAMES"') == 1
    # One step writes the list, and each of the two later steps reads it.
    assert job.count('> "$RUNNER_TEMP/games.txt"') == 1
    assert job.count('< "$RUNNER_TEMP/games.txt"') == 2


def test_every_action_is_pinned_to_a_commit_with_a_version_comment() -> None:
    for ref, rest in re.findall(r"^\s*- uses: (\S+)(.*)$", _text(), re.M):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref
        assert re.search(r"# v[0-9]+\.[0-9]+\.[0-9]+", rest), ref


def test_no_run_line_interpolates_an_expression() -> None:
    """A value that reaches a run line through `${{ }}` is a script injection (#391 review)."""
    for line in _text().splitlines():
        if line.lstrip().startswith(("run:", "- run:")):
            assert "${{" not in line, line.strip()


def test_the_job_asks_for_no_write_permission() -> None:
    """The release calls use the secret, so the workflow token needs no write scope."""
    text = _text()
    assert "permissions: {}" in text
    assert "contents: read" in job_text(text, JOB)
    assert "contents: write" not in text
