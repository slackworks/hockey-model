"""Tests for a consumer record: a confirmation look that another repository runs (#333).

A consumer look reads the same confirmation cohort as a confirmation record, so it spends
games. It does not promote a hockey-model feature, so it spends no look. Design:
docs/design/promotion-bar.md
"""

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from experiment_support import ENOUGH_GAMES, FIT_SEASONS, make_record, seed

from hockey_model.experiments.check import check_all, run_experiment
from hockey_model.experiments.models import (
    CONSUMER,
    IMMUTABLE_FIELDS,
    STATUS_REGISTERED,
    STATUS_REJECTED,
    STATUS_WITHDRAWN,
    ConsumerResult,
    ExperimentRecord,
    confirmation_result,
    validate_against_schema,
)
from hockey_model.experiments.registry import get_record
from hockey_model.experiments.schemas import EXPERIMENT_SCHEMA
from hockey_model.experiments.spend import cutoff_instant, latest_data_cutoff, text_sha256
from hockey_model.types import HockeyModelError

PROTOCOL = "phaedrus1992/sportsbettr@0d0d0d0 docs/design/2026-27-nhl-confirmation.md"
VERSION = "0123456789abcdef"
MANIFEST = f"{VERSION} 2026020001 2026-10-01T00:00:00Z\n{VERSION} 2026020002 2026-10-02T00:00:00Z\n"
ISSUE = "https://github.com/phaedrus1992/sportsbettr/issues/1420"
LINK = "https://github.com/phaedrus1992/sportsbettr/issues/1420#issuecomment-1"
CONSUMER_OBJECT: dict[str, object] = {
    "repository": "phaedrus1992/sportsbettr",
    "issue": ISSUE,
    "protocol": PROTOCOL,
    "protocol_sha256": text_sha256(PROTOCOL),
    "game_manifest": MANIFEST,
    "game_manifest_sha256": text_sha256(MANIFEST),
}
CONSUMER_DATA = {
    "id": "0004-sportsbettr-look",
    "title": "sportsbettr confirmation look on 2026-27",
    "hypothesis": "The forecast adds value to the closing price.",
    "cohort": CONSUMER,
    "data_cutoff": "2026-11-27",
    "consumer": CONSUMER_OBJECT,
    "model_version": VERSION,
    "status": STATUS_REGISTERED,
    "result": None,
}


def consumer_data(**changes: object) -> dict:
    """Return valid consumer record data, with ``changes`` applied."""
    return {**CONSUMER_DATA, **changes}


def consumer_of(**changes: object) -> dict:
    """Return the consumer object, with ``changes`` applied."""
    return {**CONSUMER_OBJECT, **changes}


def register_consumer(registry: Path, **changes: object) -> ExperimentRecord:
    """Write a consumer record into the registry and return it."""
    record = ExperimentRecord.from_dict(consumer_data(**changes))
    record.save(registry / f"{record.id}.json")
    return record


@pytest.fixture
def git_root(tmp_path: Path) -> Iterator[Path]:
    """Return a git repository with an empty experiment registry."""
    (tmp_path / "experiments").mkdir()
    _git(tmp_path, "init", "--quiet", "--initial-branch", "main")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "f@example.com")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    yield tmp_path


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
    return result.stdout


def _commit(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "record")


class TestTheRecordShape:
    """A consumer record passes the schema and holds only the fields that apply to it."""

    def test_a_consumer_record_passes_the_schema(self) -> None:
        validate_against_schema(consumer_data(), EXPERIMENT_SCHEMA, "EXPERIMENT_SCHEMA")

    def test_the_consumer_kind_is_in_the_schema(self) -> None:
        assert CONSUMER in EXPERIMENT_SCHEMA["properties"]["cohort"]["enum"]

    @pytest.mark.parametrize("field", ["title", "data_cutoff"])
    def test_the_schema_requires_the_common_fields(self, field: str) -> None:
        data = consumer_data()
        del data[field]
        with pytest.raises(HockeyModelError, match=f"'{field}' is a required property"):
            validate_against_schema(data, EXPERIMENT_SCHEMA, "EXPERIMENT_SCHEMA")

    @pytest.mark.parametrize("field", ["consumer", "model_version"])
    def test_a_consumer_record_needs_its_own_fields(self, field: str, repo_root: Path) -> None:
        # The schema holds the fields of every kind together, so the per-kind rule names these.
        data = consumer_data()
        del data[field]
        path = repo_root / "experiments" / "0004-sportsbettr-look.json"
        ExperimentRecord.from_dict(data).save(path)
        errors = check_all(repo_root=repo_root)["errors"]
        assert any(f"needs the field {field!r}" in error for error in errors)

    @pytest.mark.parametrize(
        "field",
        ["baseline", "primary_metric", "candidate_features", "look_number", "min_games"],
    )
    def test_a_consumer_record_carries_no_confirmation_field(
        self, field: str, repo_root: Path
    ) -> None:
        # The schema holds the fields of every kind together, so the per-kind rule names these.
        register_consumer(repo_root / "experiments", **{field: _confirmation_value(field)})
        errors = check_all(repo_root=repo_root)["errors"]
        assert any(f"'{field}' must not appear" in error for error in errors)

    def test_every_consumer_field_but_status_and_result_is_frozen(self) -> None:
        assert {"consumer", "model_version"} <= set(IMMUTABLE_FIELDS)
        assert "status" not in IMMUTABLE_FIELDS
        assert "result" not in IMMUTABLE_FIELDS

    def test_a_result_comes_back_as_the_consumer_result(self) -> None:
        record = ExperimentRecord.from_dict(
            consumer_data(status="promoted", result={"link": LINK, "sha256": "a" * 64})
        )
        assert isinstance(record.result, ConsumerResult)
        assert ExperimentRecord.from_dict(record.to_dict()) == record

    def test_a_result_with_keys_of_both_shapes_is_refused(self) -> None:
        with pytest.raises(HockeyModelError, match="cannot build a record"):
            ExperimentRecord.from_dict(
                consumer_data(result={"link": LINK, "sha256": "a" * 64, "games": 3})
            )


def _confirmation_value(field: str) -> object:
    """Return a plausible value for a confirmation field, for the must-not-appear tests."""
    return {
        "baseline": {"fit_id": 1, "commit": "abc123"},
        "primary_metric": "mean_per_game_log_loss",
        "candidate_features": ["xg_form"],
        "look_number": 1,
        "min_games": 10,
    }[field]


class TestHashes:
    """The record states a hash of the protocol and of the game manifest that it read."""

    @pytest.mark.parametrize("encoding", ["..", "%2e%2e"])
    def test_a_link_that_steps_up_a_level_fails_the_check(
        self, encoding: str, repo_root: Path
    ) -> None:
        # Each segment is decoded first, so the two spellings of ".." are both refused.
        link = f"https://github.com/phaedrus1992/sportsbettr/{encoding}/{encoding}/other/issues/1"
        register_consumer(repo_root / "experiments", consumer=consumer_of(issue=link))
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("is not an issue or pull request" in error for error in errors), errors

    def test_the_protocol_hash_sees_one_changed_byte(self) -> None:
        assert text_sha256(PROTOCOL) != text_sha256(PROTOCOL + " ")

    def test_the_manifest_hash_sees_one_changed_byte(self) -> None:
        assert text_sha256(MANIFEST) != text_sha256(MANIFEST + "x")

    def test_a_protocol_that_does_not_match_its_hash_fails_the_check(self, repo_root: Path):
        register_consumer(repo_root / "experiments", consumer=consumer_of(protocol_sha256="0" * 64))
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("protocol_sha256" in error for error in errors)

    def test_a_manifest_that_does_not_match_its_hash_fails_the_check(self, repo_root: Path):
        register_consumer(
            repo_root / "experiments", consumer=consumer_of(game_manifest_sha256="0" * 64)
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("game_manifest_sha256" in error for error in errors)

    def test_an_issue_in_another_repository_fails_the_check(self, repo_root: Path) -> None:
        register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(issue="https://github.com/other/repo/issues/1"),
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("is not an issue or pull request" in error for error in errors)

    def test_a_manifest_line_of_another_version_fails_the_check(self, repo_root: Path) -> None:
        other = "fedcba9876543210 2026020001 2026-10-01T00:00:00Z\n"
        register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(game_manifest=other, game_manifest_sha256=text_sha256(other)),
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("names model version" in error for error in errors)

    def test_a_malformed_manifest_line_fails_the_check(self, repo_root: Path) -> None:
        bad = "not a manifest line\n"
        register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(game_manifest=bad, game_manifest_sha256=text_sha256(bad)),
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("write '<model_version> <game_id>" in error for error in errors)

    def test_an_empty_manifest_fails_the_check(self, repo_root: Path) -> None:
        register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(game_manifest="", game_manifest_sha256=text_sha256("")),
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("game_manifest is empty" in error for error in errors), errors

    def test_a_consumer_record_with_a_hockey_model_result_fails_the_check(
        self, repo_root: Path
    ) -> None:
        register_consumer(
            repo_root / "experiments",
            status=STATUS_REJECTED,
            result={
                "games": 20,
                "difference": 0.001,
                "interval": [0.0, 0.002],
                "csv_path": "experiments/results/0004.csv",
                "csv_hash": "a" * 64,
            },
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("holds the consumer result" in error for error in errors), errors


class TestTheCheck:
    """A consumer record passes the check, and no confirmation run may see the games it spends."""

    def test_a_consumer_record_passes_the_check(self, repo_root: Path) -> None:
        register_consumer(repo_root / "experiments")
        result = check_all(repo_root=repo_root)
        assert result["ok"] is True, result["errors"]

    def test_a_consumer_record_spends_no_look(self, repo_root: Path) -> None:
        registry = repo_root / "experiments"
        register_consumer(registry, id="0001-consumer")
        # The confirmation cutoff is after the consumer cutoff, so the spend floor allows it.
        make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": "2026-11-30"}).save(
            registry / "0002-confirm.json"
        )
        result = check_all(repo_root=repo_root)
        assert result["ok"] is True, result["errors"]

    def test_an_edit_after_registration_fails_the_check(self, git_root: Path) -> None:
        registry = git_root / "experiments"
        register_consumer(registry, title="sportsbettr confirmation look on 2026-27")
        _commit(git_root)
        register_consumer(registry, title="sportsbettr confirmation look, edited")
        errors = check_all(repo_root=git_root)["errors"]
        assert any("immutable field(s) title changed" in error for error in errors), errors

    def test_a_result_beside_a_registered_status_fails_the_check(self, repo_root: Path) -> None:
        register_consumer(repo_root / "experiments", result={"link": LINK, "sha256": "a" * 64})
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("holds a result" in error for error in errors)

    def test_a_promoted_consumer_record_passes_the_check(self, repo_root: Path) -> None:
        register_consumer(
            repo_root / "experiments",
            status="promoted",
            result={"link": LINK, "sha256": "a" * 64},
        )
        result = check_all(repo_root=repo_root)
        assert result["ok"] is True, result["errors"]

    def test_a_rejected_consumer_record_needs_a_result(self, repo_root: Path) -> None:
        register_consumer(repo_root / "experiments", status="rejected")
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("holds no result" in error for error in errors)

    def test_a_result_link_in_another_repository_fails_the_check(self, repo_root: Path) -> None:
        register_consumer(
            repo_root / "experiments",
            status="promoted",
            result={"link": "https://github.com/other/repo/issues/1", "sha256": "a" * 64},
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("result.link" in error for error in errors)

    def test_a_consumer_record_never_runs(self, repo_root: Path, store) -> None:
        record = register_consumer(repo_root / "experiments")
        with pytest.raises(HockeyModelError, match="consumer look"):
            run_experiment(record.id, store, repo_root=repo_root)
        assert get_record(record.id, repo_root).status == STATUS_REGISTERED


class TestTheSpendRule:
    """The next confirmation record scores only games after the latest registered cutoff."""

    def test_the_latest_cutoff_among_the_registered_records_is_the_floor(self) -> None:
        records = [
            ExperimentRecord.from_dict(consumer_data(data_cutoff="2026-11-27")),
            ExperimentRecord.from_dict(
                consumer_data(id="0005-other", status=STATUS_WITHDRAWN, data_cutoff="2026-12-01")
            ),
        ]
        assert latest_data_cutoff(records) == cutoff_instant(records[0])

    def test_a_withdrawn_record_spends_no_game(self) -> None:
        withdrawn = ExperimentRecord.from_dict(
            consumer_data(status=STATUS_WITHDRAWN, data_cutoff="2026-12-01")
        )
        assert latest_data_cutoff([withdrawn]) is None

    def test_an_exploration_record_spends_no_game(self) -> None:
        exploration = make_record({"cohort": "exploration", "data_cutoff": "2026-12-01"})
        assert latest_data_cutoff([exploration]) is None

    def test_no_record_spends_nothing(self) -> None:
        assert latest_data_cutoff([]) is None

    def test_a_confirmation_run_refuses_games_at_or_before_a_consumer_cutoff(
        self, repo_root: Path, store
    ) -> None:
        seed(store, FIT_SEASONS)
        # Four times the floor, so a cohort that held only the unspent games would run.
        seed(store, [20262027], first_id=1000, games=ENOUGH_GAMES * 4)
        # The consumer reads through 2026-11-10. The confirmation cutoff is earlier, so its
        # cohort holds the games of 2026-11-02 to 2026-11-10, which the consumer already reads.
        register_consumer(repo_root / "experiments", data_cutoff="2026-11-10")
        make_record(
            {"id": "0005-confirm", "data_cutoff": "2026-10-31", "min_games": 1, "look_number": 1}
        ).save(repo_root / "experiments" / "0005-confirm.json")
        with pytest.raises(HockeyModelError, match="another registered record already reads them"):
            run_experiment("0005-confirm", store, repo_root=repo_root)

    def test_a_confirmation_run_scores_only_games_after_the_consumer_cutoff(
        self, repo_root: Path, store
    ) -> None:
        seed(store, FIT_SEASONS)
        # Four times the bootstrap floor, so the games after the consumer cutoff still fill it.
        seed(store, [20262027], first_id=1000, games=ENOUGH_GAMES * 4)
        register_consumer(repo_root / "experiments", data_cutoff="2026-11-10")
        make_record(
            {"id": "0005-confirm", "data_cutoff": "2026-11-10", "min_games": 1, "look_number": 1}
        ).save(repo_root / "experiments" / "0005-confirm.json")
        payload, _ = run_experiment("0005-confirm", store, repo_root=repo_root)
        assert payload.get("status") in {"promoted", "rejected", "inconclusive"}
        saved = get_record("0005-confirm", repo_root)
        result = confirmation_result(saved.result)
        assert result is not None
        # The games seeded from 2026-11-02 to 2026-11-10 are spent, so the run scores fewer.
        assert result.games < ENOUGH_GAMES * 4
