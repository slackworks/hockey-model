"""Tests for the git-history helpers of the experiment checker.

Covers:
- git failures: a missing binary and an unexpected git error are errors, not "untracked"
- deleted_record_ids in a repository with no commits and outside any repository
"""

import json
import subprocess
from pathlib import Path

import pytest
from experiment_support import VALID_RECORD_DATA
from hypothesis import given, settings
from hypothesis import strategies as st

from hockey_model.experiments import history
from hockey_model.experiments.history import (
    check_immutable_fields,
    check_one_shot,
    deleted_record_ids,
    registration_commit,
)
from hockey_model.experiments.models import IMMUTABLE_FIELDS, ExperimentRecord
from hockey_model.types import HockeyModelError


def test_a_missing_git_binary_is_an_error(monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> None:
    """Without git the checker says so, instead of reporting the record as untracked."""

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(history.subprocess, "run", no_git)
    with pytest.raises(HockeyModelError, match="git is not installed"):
        registration_commit("0001-valid", repo_root)


def test_an_unexpected_git_failure_is_an_error(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> None:
    """A git error that is not "not a repository" stops the check, for example a bad owner."""
    # A bad owner can only happen in a repository, so the directory carries a .git entry.
    (repo_root / ".git").mkdir()

    def broken(args, **kwargs):
        return subprocess.CompletedProcess(args, 128, "", "fatal: detected dubious ownership")

    monkeypatch.setattr(history.subprocess, "run", broken)
    with pytest.raises(HockeyModelError, match="dubious ownership"):
        registration_commit("0001-valid", repo_root)


def test_a_directory_outside_a_repository_has_no_registration_commit(repo_root: Path) -> None:
    """A plain directory is not a work tree, so the record is simply untracked."""
    assert registration_commit("0001-valid", repo_root) is None


def test_deleted_record_ids_is_empty_outside_a_repository(repo_root: Path) -> None:
    """With no repository, no record counts as deleted."""
    assert deleted_record_ids([], repo_root) == []


def test_deleted_record_ids_is_empty_before_the_first_commit(repo_root: Path) -> None:
    """A repository with no commits has nothing tracked at HEAD."""
    subprocess.run(["git", "init"], cwd=repo_root, capture_output=True, check=True)
    assert deleted_record_ids([], repo_root) == []


_ID = "0001-valid"
_RESULTS = (None, "a", "b", "c")


def _git(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=Fixture", "-c", "user.email=f@example.com"]
    subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", *args],
        cwd=root,
        capture_output=True,
        check=True,
    )


def _record(result: str | None = None, **changes: object) -> ExperimentRecord:
    data = {**VALID_RECORD_DATA, **changes}
    if result is not None:
        data["status"] = "rejected"
        data["result"] = {
            "games": 20,
            "difference": 0.001,
            "interval": [0.0, 0.002],
            "csv_path": f"experiments/results/{result}.csv",
            "csv_hash": "0" * 64,
        }
    return ExperimentRecord.from_dict(data)


def _commit(root: Path, record: ExperimentRecord) -> None:
    path = root / "experiments" / f"{_ID}.json"
    record.save(path)
    _git(root, "add", "experiments")
    _git(root, "commit", "--allow-empty", "-m", "state")


@settings(max_examples=25, deadline=None)
@given(st.lists(st.sampled_from(_RESULTS), min_size=1, max_size=5))
def test_one_shot_fails_exactly_when_a_committed_result_differs_from_head(
    tmp_path_factory: pytest.TempPathFactory, results: list[str | None]
) -> None:
    root = tmp_path_factory.mktemp("repo")
    (root / "experiments").mkdir()
    _git(root, "init")
    for result in results:
        _commit(root, _record(result))
    head = _record(results[-1])
    committed = {r for r in results if r is not None}
    differs = any(r != results[-1] for r in committed)
    if differs:
        with pytest.raises(HockeyModelError, match="one-shot"):
            check_one_shot(head, root)
    else:
        check_one_shot(head, root)


# One replacement value for each frozen field except the id, which names the record itself.
_CHANGED = {
    "title": "Another title",
    "hypothesis": "Another hypothesis.",
    "cohort": "exploration",
    "data_cutoff": "2026-11-30",
    "primary_metric": "brier",
    "baseline": {"fit_id": 2, "commit": "def456"},
    "selection_folds": [[20152016, 20162017]],
    "min_games": 11,
    "expected_effect": -0.5,
    "promotion_criterion": "another criterion",
    "failure_outcome": "another outcome",
    "candidate_features": ["rest"],
    "look_number": 2,
    "consumer": {
        "repository": "phaedrus1992/sportsbettr",
        "issue": "https://github.com/phaedrus1992/sportsbettr/issues/1420",
        "protocol": "the protocol",
        "protocol_sha256": "0" * 64,
        "game_manifest": "0123456789abcdef 1 2026-10-01T00:00:00Z\n",
        "game_manifest_sha256": "1" * 64,
    },
    "model_version": "0123456789abcdef",
}


def test_the_frozen_field_list_is_fully_exercised() -> None:
    """A new frozen field must get a replacement value above, or this test fails."""
    assert set(_CHANGED) | {"id"} == set(IMMUTABLE_FIELDS)


@settings(max_examples=20, deadline=None)
@given(changed=st.sets(st.sampled_from(sorted(_CHANGED))), status=st.booleans())
def test_immutable_fields_fail_exactly_when_a_frozen_field_changed(
    tmp_path_factory: pytest.TempPathFactory, changed: set[str], status: bool
) -> None:
    root = tmp_path_factory.mktemp("repo")
    (root / "experiments").mkdir()
    _git(root, "init")
    _commit(root, _record())
    commit = registration_commit(_ID, root)
    assert commit is not None
    # The status and the result are not frozen, so they change with no effect on the check.
    current = _record("a" if status else None, **{name: _CHANGED[name] for name in changed})
    if changed:
        with pytest.raises(HockeyModelError, match="immutable") as caught:
            check_immutable_fields(current, commit, root)
        assert all(name in str(caught.value) for name in changed)
    else:
        check_immutable_fields(current, commit, root)


def test_a_frozen_field_that_changed_around_a_result_and_changed_back_fails(
    repo_root: Path,
) -> None:
    """The run saw the changed field, so restoring it later does not restore the record."""
    _git(repo_root, "init")
    _commit(repo_root, _record())
    registered = registration_commit(_ID, repo_root)
    assert registered is not None
    _commit(repo_root, _record("a", look_number=2))
    with pytest.raises(HockeyModelError, match="look_number"):
        check_immutable_fields(_record("a"), registered, repo_root)


def test_a_record_moved_away_and_back_keeps_the_commits_of_its_path(repo_root: Path) -> None:
    """A rename that git reports must not hide the commits that held the result."""
    _git(repo_root, "init")
    _commit(repo_root, _record("a"))
    path = repo_root / "experiments" / f"{_ID}.json"
    other = repo_root / "experiments" / "0001-other.json"
    other.write_text(
        json.dumps({"id": "0001-other", "title": "Another record", "status": "registered"}) + "\n"
    )
    path.unlink()
    _git(repo_root, "add", "-A", "experiments")
    _git(repo_root, "commit", "-m", "replace the record")
    _git(repo_root, "mv", str(other), str(path))
    _git(repo_root, "commit", "-m", "move it back")
    with pytest.raises(HockeyModelError, match="one-shot"):
        check_one_shot(_record(), repo_root)


def _init_main(root: Path) -> None:
    (root / "experiments").mkdir(exist_ok=True)
    _git(root, "init", "-b", "main")


def test_a_result_on_a_side_branch_that_a_merge_discarded_stays_in_the_history(
    repo_root: Path,
) -> None:
    """Git hides a side branch from a path log when the merge keeps the other side."""
    _init_main(repo_root)
    _commit(repo_root, _record())
    _git(repo_root, "switch", "-c", "side")
    _commit(repo_root, _record("a"))
    _git(repo_root, "switch", "main")
    _git(repo_root, "merge", "-s", "ours", "--no-ff", "side", "-m", "keep main")
    with pytest.raises(HockeyModelError, match="one-shot"):
        check_one_shot(_record(), repo_root)


def test_a_record_that_a_merge_deleted_is_a_deleted_record(repo_root: Path) -> None:
    """A deletion that only the merge commit holds is a deletion of the record."""
    _init_main(repo_root)
    _commit(repo_root, _record("a"))
    _git(repo_root, "switch", "-c", "side")
    (repo_root / "experiments" / "0002-other.json").write_text("{}\n")
    _git(repo_root, "add", "experiments")
    _git(repo_root, "commit", "-m", "side work")
    _git(repo_root, "switch", "main")
    _git(repo_root, "commit", "--allow-empty", "-m", "main work")
    _git(repo_root, "merge", "--no-ff", "--no-commit", "side")
    _git(repo_root, "rm", "-q", f"experiments/{_ID}.json")
    _git(repo_root, "commit", "-m", "merge and drop the record")
    assert deleted_record_ids([], repo_root) == [_ID]


def test_a_repository_with_no_commit_has_no_registration_commit(repo_root: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo_root, capture_output=True, check=True)
    (repo_root / "experiments" / f"{_ID}.json").write_text("{}\n")
    assert registration_commit(_ID, repo_root) is None


_COMMITS = st.lists(
    st.tuples(
        st.text("0123456789abcdef", min_size=1, max_size=8),
        st.lists(st.from_regex(r"experiments/[0-9]{4}-[a-z]+\.json", fullmatch=True), max_size=2),
    ),
    max_size=5,
)


@given(_COMMITS)
def test_a_history_log_gives_each_name_with_the_commit_before_it(
    commits: list[tuple[str, list[str]]],
) -> None:
    text = "".join(
        f"commit:{sha}\n" + "".join(f"{name}\n" for name in names) for sha, names in commits
    )
    assert history.parse_history_log(text) == [
        (sha, name) for sha, names in commits for name in names
    ]


@given(st.from_regex(r"experiments/[0-9]{4}-[a-z]+\.json", fullmatch=True), _COMMITS)
def test_a_name_before_the_first_commit_line_of_a_history_log_is_an_error(
    name: str, commits: list[tuple[str, list[str]]]
) -> None:
    text = f"{name}\n" + "".join(f"commit:{sha}\n" for sha, _ in commits)
    with pytest.raises(HockeyModelError, match="before any commit"):
        history.parse_history_log(text)


@given(
    st.one_of(
        st.text(),
        st.builds(
            json.dumps,
            st.recursive(
                st.none() | st.booleans() | st.integers() | st.text(),
                lambda inner: (
                    st.lists(inner, max_size=3)
                    | st.dictionaries(st.text(max_size=5), inner, max_size=3)
                ),
                max_leaves=8,
            ),
        ),
    )
)
def test_a_stored_record_text_is_a_json_object_or_a_named_error(text: str) -> None:
    try:
        parsed = history.parse_record_object(text, "commit abc of experiments/0001-valid.json")
    except HockeyModelError as error:
        assert "commit abc" in str(error)
    else:
        assert isinstance(parsed, dict)
        assert parsed == json.loads(text)


def test_a_result_that_only_a_merge_commit_wrote_stays_in_the_history(repo_root: Path) -> None:
    """A conflict-resolving merge holds its own copy of the record, so a later change sees it."""
    _init_main(repo_root)
    _commit(repo_root, _record())
    _git(repo_root, "switch", "-c", "side")
    _commit(repo_root, _record(title="Side title"))
    _git(repo_root, "switch", "main")
    _commit(repo_root, _record(title="Main title"))
    subprocess.run(["git", "merge", "--no-ff", "side"], cwd=repo_root, capture_output=True)
    _commit(repo_root, _record("a"))
    _git(repo_root, "commit", "--amend", "--no-edit", "-m", "merge with a result")
    _commit(repo_root, _record())
    with pytest.raises(HockeyModelError, match="one-shot"):
        check_one_shot(_record(), repo_root)
