"""Tests for the checks that read the whole registry, not one record.

The spend rule needs no store, so a look that would score a game which an earlier spending
record already reads fails here, before an operator waits for a cohort that can never run.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from experiment_support import (
    consumer_object,
    make_consumer_record,
    make_record,
    manifest_ending,
    register,
)

from hockey_model.experiments.check import check_all
from hockey_model.experiments.registry_checks import floor_errors
from hockey_model.experiments.spend import text_sha256

_MANIFEST_GAMES = 1000


def _consumer_ending(day: str, **changes: object):
    """Return a consumer record whose last manifest start falls on ``day``.

    The floor of a consumer record is the later of its cutoff and its last manifest start, so
    a test that needs a known floor moves the manifest rather than the cutoff. The manifest
    spreads from two days after the cutoff, so its first game follows the training data.
    """
    last = datetime.fromisoformat(day).replace(tzinfo=UTC)
    cutoff = datetime.fromisoformat(str(changes.get("data_cutoff", "2026-09-30"))).replace(
        tzinfo=UTC
    )
    manifest = manifest_ending(_MANIFEST_GAMES, last, cutoff + timedelta(days=2))
    return make_consumer_record(
        consumer=consumer_object(
            game_manifest=manifest, game_manifest_sha256=text_sha256(manifest)
        ),
        **changes,
    )


def _spend_order(repo_root: Path, first: str, second: str) -> list[str]:
    """Register a consumer record that reads through ``first``, then a confirmation record."""
    registry = repo_root / "experiments"
    register(registry, _consumer_ending(first, id="0001-consumer").to_dict())
    confirmation = make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": second})
    confirmation.save(registry / "0002-confirm.json")
    return check_all(repo_root=repo_root)["errors"]


class TestTheFloorCheck:
    """A look whose cutoff is not after an earlier spending record cannot run."""

    def test_a_later_record_inside_an_earlier_cutoff_is_reported(self, repo_root: Path) -> None:
        errors = _spend_order(repo_root, "2026-11-27", "2026-11-20")
        assert any("an earlier spending record" in error for error in errors), errors

    def test_a_later_record_after_an_earlier_cutoff_passes(self, repo_root: Path) -> None:
        assert not any(
            "spending record" in error
            for error in _spend_order(repo_root, "2026-11-20", "2026-11-27")
        )

    def test_a_consumer_manifest_past_its_cutoff_sets_the_floor(self, repo_root: Path) -> None:
        # The consumer cutoff is early, the manifest runs late, and a confirmation look sits
        # between them. Its run would score games the consumer already read, so the check
        # refuses it and names the floor date, which is the last manifest day.
        errors = _spend_order(repo_root, "2027-03-01", "2026-12-15")
        assert any("an earlier spending record reads (2027-03-01)" in error for error in errors), (
            errors
        )

    def test_a_withdrawn_record_sets_no_floor(self) -> None:
        withdrawn = _consumer_ending("2026-11-27", id="0001-consumer", status="withdrawn")
        assert floor_errors([withdrawn]) == []

    def test_an_exploration_record_sets_no_floor(self) -> None:
        exploration = make_record({"cohort": "exploration", "data_cutoff": "2026-11-27"})
        assert floor_errors([exploration]) == []

    def test_the_floor_reads_records_in_number_order(self) -> None:
        records = [
            make_record({"id": "0002-confirm", "look_number": 1, "data_cutoff": "2026-11-27"}),
            _consumer_ending("2026-11-20", id="0001-consumer"),
        ]
        assert floor_errors(records) == []
