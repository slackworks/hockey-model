"""The checks that look at the whole registry, not at one record."""

from collections.abc import Callable, Sequence
from pathlib import Path

from hockey_model.experiments.history import deleted_record_ids, history_unavailable_reason
from hockey_model.experiments.models import SPENDING_COHORTS, STATUS_WITHDRAWN, ExperimentRecord
from hockey_model.experiments.registry import duplicate_numbers, misnamed_record_files
from hockey_model.experiments.spend import cutoff_instant, latest_data_cutoff
from hockey_model.types import HockeyModelError


def registry_errors(ids: list[str], repo_root: Path) -> list[str]:
    """Return the errors that belong to the registry as a whole, not to one record."""
    errors = [
        f"registry number {number} is used by more than one record; a new record needs a new number"
        for number in duplicate_numbers(ids)
    ]
    errors.extend(
        f"{record_id}: tracked in the repository history but missing from the working tree; "
        "a registered record cannot be deleted. To drop a record that never ran, set its "
        "status to 'withdrawn' instead"
        for record_id in deleted_record_ids(ids, repo_root)
    )
    errors.extend(
        f"{name}: the registry holds this JSON file, but its name is not a record id, so the "
        "look count skips it; rename it to NNNN-slug.json or remove it"
        for name in misnamed_record_files(repo_root)
    )
    return errors


def registry_notes(repo_root: Path) -> list[str]:
    """Return the checks that did not run, so a quiet output is not read as a pass."""
    reason = history_unavailable_reason(repo_root)
    if reason is None:
        return []
    return [f"deletion history not checked: {reason}"]


def floor_errors(records: Sequence[ExperimentRecord]) -> list[str]:
    """Return the looks that a spending record with a lower number already outlived.

    The run rule reads the cutoff of every other spending record, so a look refuses only when
    the record it would reuse games from is already registered. This check reads the same set in
    the same order: it compares a record with the spending records of a lower number only, and
    a record whose own cutoff sits after those is fine. A record that reuses games spends no
    look before an operator runs it, so the check reports it here, before any wait for a cohort
    that can never run.
    """
    errors: list[str] = []
    by_number = sorted(records, key=lambda record: record.id)
    for index, record in enumerate(by_number):
        if record.cohort not in SPENDING_COHORTS or record.status == STATUS_WITHDRAWN:
            continue
        floor = latest_data_cutoff(by_number[:index])
        if floor is None or floor <= cutoff_instant(record):
            continue
        errors.append(
            f"{record.id}: its data_cutoff {record.data_cutoff} is at or before the last game an "
            f"earlier spending record reads ({floor.date().isoformat()}), so its look reads games "
            "that record already reads; register it with a data_cutoff after that game"
        )
    return errors


def registry_overlaps(load: Callable[[str], ExperimentRecord], ids: Sequence[str]) -> list[str]:
    """Return the floor errors of the records that load, and skip a record that does not.

    The check runs over the whole registry, so a record that fails to load is reported by its
    own entry and must not stop the floor check for every other record.
    """
    records: list[ExperimentRecord] = []
    for record_id in ids:
        try:
            records.append(load(record_id))
        except HockeyModelError:
            continue
    return floor_errors(records)
