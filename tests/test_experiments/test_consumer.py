"""Tests for a consumer record: a confirmation look that another repository runs (#333).

A consumer look reads the same confirmation cohort as a confirmation record, so it spends
games. It does not promote a hockey-model feature, so it spends no look. Design:
docs/design/promotion-bar.md
"""

import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from experiment_support import (
    CONSUMER_ISSUE,
    CONSUMER_LINK,
    CONSUMER_MANIFEST,
    CONSUMER_PROTOCOL,
    CONSUMER_VERSION,
    ENOUGH_GAMES,
    FIT_SEASONS,
    VALID_CONSUMER_DATA,
    VALID_CONSUMER_OBJECT,
    make_record,
    manifest_ending,
    manifest_of,
    seed,
)

from hockey_model.experiments.check import check_all, run_experiment
from hockey_model.experiments.models import (
    CONSUMER,
    IMMUTABLE_FIELDS,
    STATUS_REGISTERED,
    STATUS_REJECTED,
    STATUS_WITHDRAWN,
    ConsumerResult,
    ExperimentRecord,
    validate_against_schema,
)
from hockey_model.experiments.registry import get_record
from hockey_model.experiments.schemas import EXPERIMENT_SCHEMA
from hockey_model.experiments.spend import (
    CONSUMER_MIN_GAMES,
    cutoff_instant,
    latest_data_cutoff,
    spends_through,
    text_sha256,
)
from hockey_model.types import HockeyModelError

PROTOCOL = CONSUMER_PROTOCOL
VERSION = CONSUMER_VERSION
MANIFEST = CONSUMER_MANIFEST
ISSUE = CONSUMER_ISSUE
LINK = CONSUMER_LINK
CONSUMER_OBJECT: dict[str, object] = dict(VALID_CONSUMER_OBJECT)
CONSUMER_DATA = dict(VALID_CONSUMER_DATA)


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

    def test_a_manifest_below_the_game_minimum_fails_the_check(self, repo_root: Path) -> None:
        # #38 keeps its 1,000-game confirmation minimum for the consumer protocol.
        short = manifest_of(CONSUMER_MIN_GAMES - 1)
        register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(game_manifest=short, game_manifest_sha256=text_sha256(short)),
        )
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("a consumer look needs 1000" in error for error in errors), errors

    def test_a_manifest_game_at_the_cutoff_fails_the_check(self, repo_root: Path) -> None:
        # On a consumer record data_cutoff is the training cutoff, so a scored game at or
        # before it is a game the model already saw.
        errors = self._manifest_from(repo_root, "2026-10-05", data_cutoff="2026-10-05")
        assert any("at or before the data_cutoff" in error for error in errors), errors

    def test_a_manifest_game_before_the_cutoff_fails_the_check(self, repo_root: Path) -> None:
        errors = self._manifest_from(repo_root, "2026-10-01", data_cutoff="2026-10-05")
        assert any("at or before the data_cutoff" in error for error in errors), errors

    def test_a_manifest_after_the_cutoff_passes_the_check(self, repo_root: Path) -> None:
        # A cutoff day runs to the end of that Eastern day, about 04:00Z the next morning, so
        # the manifest starts two days later to sit clearly after it.
        errors = self._manifest_from(repo_root, "2026-10-08", data_cutoff="2026-10-05")
        assert not any("data_cutoff" in error for error in errors), errors

    def _manifest_from(self, repo_root: Path, start: str, data_cutoff: str) -> list[str]:
        """Register a consumer record whose manifest starts on ``start``, and return errors."""
        manifest = manifest_of(
            CONSUMER_MIN_GAMES, start=datetime.fromisoformat(start).replace(tzinfo=UTC)
        )
        register_consumer(
            repo_root / "experiments",
            data_cutoff=data_cutoff,
            consumer=consumer_of(
                game_manifest=manifest, game_manifest_sha256=text_sha256(manifest)
            ),
        )
        return check_all(repo_root=repo_root)["errors"]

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
        # The confirmation cutoff is after the consumer's last manifest game, so the floor
        # allows it.
        make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": "2027-06-30"}).save(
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

    def test_an_inconclusive_consumer_record_passes_with_a_result(self, repo_root: Path) -> None:
        # #38 keeps the power rule in force for the consumer protocol, so an underpowered look
        # is a real outcome and not a forced "rejected".
        register_consumer(
            repo_root / "experiments",
            status="inconclusive",
            result={"link": LINK, "sha256": "a" * 64},
        )
        result = check_all(repo_root=repo_root)
        assert result["ok"] is True, result["errors"]

    def test_an_inconclusive_consumer_record_needs_a_result(self, repo_root: Path) -> None:
        register_consumer(repo_root / "experiments", status="inconclusive")
        errors = check_all(repo_root=repo_root)["errors"]
        assert any("holds no result" in error for error in errors), errors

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
            ExperimentRecord.from_dict(consumer_data(data_cutoff="2026-09-30")),
            ExperimentRecord.from_dict(
                consumer_data(id="0005-other", status=STATUS_WITHDRAWN, data_cutoff="2026-12-01")
            ),
        ]
        # The floor is the last game the live record reads, which is its manifest's last line.
        floor = latest_data_cutoff(records)
        assert floor == spends_through(records[0])
        assert floor is not None
        assert floor > cutoff_instant(records[0])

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

    def test_a_confirmation_run_refuses_games_inside_the_consumer_window(
        self, repo_root: Path, store
    ) -> None:
        seed(store, FIT_SEASONS)
        # Four times the bootstrap floor, so only the spend rule can refuse this run.
        seed(store, [20262027], first_id=1000, games=ENOUGH_GAMES * 4)
        # The consumer cutoff is early and its manifest runs into the confirmation window, so a
        # confirmation cutoff after the consumer data_cutoff still scores games the manifest
        # read. The floor comes from the manifest, not from the cutoff (#377).
        cutoff = datetime(2026, 9, 30, tzinfo=UTC)
        last = datetime(2026, 11, 9, tzinfo=UTC)
        manifest = manifest_ending(CONSUMER_MIN_GAMES, last, cutoff + timedelta(days=2))
        record = register_consumer(
            repo_root / "experiments",
            consumer=consumer_of(
                game_manifest=manifest, game_manifest_sha256=text_sha256(manifest)
            ),
        )
        assert spends_through(record) == last
        make_record(
            {"id": "0005-confirm", "data_cutoff": "2026-11-04", "min_games": 1, "look_number": 1}
        ).save(repo_root / "experiments" / "0005-confirm.json")
        with pytest.raises(HockeyModelError, match="another registered record already reads them"):
            run_experiment("0005-confirm", store, repo_root=repo_root)
        assert get_record("0005-confirm", repo_root).status == STATUS_REGISTERED
