"""Tests for .github/workflows/publish-pbp.yml: its group, its token, and its steps (#391)."""

import re
from pathlib import Path

from mutation_copy import require_path
from workflow_support import assert_actions_pinned, assert_no_run_interpolation, job_text

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = require_path(ROOT / ".github" / "workflows" / "publish-pbp.yml")
JOB = "publish-the-named-games"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _job() -> str:
    return job_text(_text(), JOB)


def test_the_group_is_one_season_and_never_cancels() -> None:
    """The index is a read-modify-write of one asset, so two publishes must never overlap."""
    text = _text()
    assert "group: hockey-model-pbp-${{ inputs.season }}" in text
    assert "cancel-in-progress: false" in text


def test_the_group_is_on_the_workflow_and_not_on_a_job() -> None:
    """A job-level group would let a second job of the run start before the first finishes."""
    text = _text()
    assert re.search(r"^concurrency:$", text, re.MULTILINE)
    assert "concurrency" not in _job()


def test_the_season_comes_from_a_dispatch_input_that_the_group_reads() -> None:
    """The group names a season, so an input that the group cannot read names no group."""
    text = _text()
    assert "workflow_dispatch:" in text
    assert "season:" in text
    assert "required: true" in text


def test_every_release_call_gets_the_token_and_that_step_runs_the_script() -> None:
    """The script reads GH_TOKEN once and gives it to the release calls alone (#313)."""
    job = _job()
    publish = job.split("- name: Publish the games", 1)[1]
    assert "GH_TOKEN: ${{ secrets.PBP_RELEASE_TOKEN }}" in publish
    assert "scripts/publish-pbp.sh" in publish


def test_the_publish_step_names_the_whole_list_in_one_call() -> None:
    """One call writes the index once, and a failed game does not stop the games after it.

    A loop of one game per call was the pattern that #393 exists to remove: it downloads,
    rewrites, and uploads the index once per game, and the Actions shell stops at the first
    game that fails, so the games that follow it never publish.
    """
    publish = _job().split("- name: Publish the games", 1)[1]
    assert '--games-file "$RUNNER_TEMP/games.txt"' in publish
    assert '--game "$game"' not in publish
    assert "while read" not in publish


def test_the_reconcile_step_gets_no_token() -> None:
    """store reconcile runs package code, so a token on its step would reach that code."""
    reconcile = _job().split("- name: Reconcile each game", 1)[1].split("- name:", 1)[0]
    assert "GH_TOKEN" not in reconcile
    assert "store reconcile --game" in reconcile


def test_nothing_swallows_a_failed_reconcile() -> None:
    """A run must stop on an unpublishable game, so no step may make its exit code zero."""
    job = _job()
    assert "|| true" not in job
    assert "|| :" not in job
    assert "continue-on-error" not in job
    assert "if: always()" not in job


def test_the_workflow_runs_reconcile_before_it_publishes() -> None:
    job = _job()
    assert "store reconcile" in job
    assert "scripts/publish-pbp.sh" in job
    assert job.index("store reconcile") < job.index("scripts/publish-pbp.sh")


def test_one_list_drives_both_steps() -> None:
    """A run must publish the games that it reconciled, so one read of the input feeds both."""
    job = _job()
    assert job.count('--input "$GAMES"') == 1
    # One step writes the list. The reconcile step reads it, and the publish step names it.
    assert job.count('> "$RUNNER_TEMP/games.txt"') == 1
    assert job.count('< "$RUNNER_TEMP/games.txt"') == 1
    assert job.count('--games-file "$RUNNER_TEMP/games.txt"') == 1


def test_a_missing_store_cache_stops_the_run() -> None:
    """A restore that matched no entry leaves no store, so the run must stop at the guard."""
    text = _text()
    guard = text.split("- name: Name a missing store cache", 1)[1].split("- name:", 1)[0]
    assert "steps.restore.outputs.cache-matched-key == ''" in guard
    assert "exit 1" in guard


def test_a_typo_stops_the_run_before_the_restore() -> None:
    """The season and the list need only the repo, so a typo must not pay for a restore."""
    text = _text()
    assert text.index("Read the game ids") < text.index("id: restore")
    assert text.index("Read the game ids") < text.index("Name a missing store cache")


def test_a_partial_store_stops_the_run_and_the_log_names_its_entry() -> None:
    """A partial store publishes an old game as provisional, so the run must refuse it."""
    step = _job().split("- name: Refuse a partial store", 1)[1].split("- name:", 1)[0]
    assert "store.db.backfilled" in step
    assert '-f "$STORE_MARKER"' in step
    assert "cache-matched-key" in step
    assert "store reconcile" not in step


def test_an_empty_list_or_a_season_of_another_shape_stops_the_run() -> None:
    step = _job().split("- name: Read the game ids", 1)[1].split("- name:", 1)[0]
    assert "^[0-9]{8}$" in step
    assert '-s "$RUNNER_TEMP/games.txt"' in step


def test_every_action_is_pinned_to_a_commit_with_a_version_comment() -> None:
    assert_actions_pinned(_text())


def test_no_run_line_interpolates_an_expression() -> None:
    """A value that reaches a run line through `${{ }}` is a script injection (#391 review)."""
    assert_no_run_interpolation(_text())


def test_the_job_asks_for_no_write_permission() -> None:
    """The release calls use the secret, so the workflow token needs no write scope."""
    text = _text()
    assert "permissions: {}" in text
    assert "contents: read" in _job()
    assert "contents: write" not in text
