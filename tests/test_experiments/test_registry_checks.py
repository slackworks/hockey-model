"""Tests for the checks that read the whole registry, not one record.

The spend rule needs no store, so a look that would score a game which an earlier spending
record already reads fails here, before an operator waits for a cohort that can never run.
"""

from pathlib import Path

from experiment_support import make_consumer_record, make_record, register

from hockey_model.experiments.check import check_all
from hockey_model.experiments.registry_checks import floor_errors


def _spend_order(repo_root: Path, first: str, second: str) -> list[str]:
    """Register a consumer record then a confirmation record, and return the check errors."""
    registry = repo_root / "experiments"
    register(registry, make_consumer_record(id="0001-consumer", data_cutoff=first).to_dict())
    confirmation = make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": second})
    confirmation.save(registry / "0002-confirm.json")
    return check_all(repo_root=repo_root)["errors"]


class TestTheFloorCheck:
    """A look whose cutoff is not after an earlier spending record cannot run."""

    def test_a_later_record_inside_an_earlier_cutoff_is_reported(self, repo_root: Path) -> None:
        errors = _spend_order(repo_root, "2026-11-27", "2026-11-20")
        assert any("an earlier spending record" in error for error in errors), errors

    def test_a_later_record_after_an_earlier_cutoff_passes(self, repo_root: Path) -> None:
        assert _spend_order(repo_root, "2026-11-20", "2026-11-27") == []

    def test_a_withdrawn_record_sets_no_floor(self) -> None:
        withdrawn = make_consumer_record(
            id="0001-consumer", data_cutoff="2026-11-27", status="withdrawn"
        )
        assert floor_errors([withdrawn]) == []

    def test_an_exploration_record_sets_no_floor(self) -> None:
        exploration = make_record({"cohort": "exploration", "data_cutoff": "2026-11-27"})
        assert floor_errors([exploration]) == []

    def test_the_floor_reads_records_in_number_order(self) -> None:
        records = [
            make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": "2026-11-27"}),
            make_consumer_record(id="0001-consumer", data_cutoff="2026-11-20"),
        ]
        assert floor_errors(records) == []
