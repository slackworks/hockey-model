"""The fields that each cohort kind carries, and the fields that a kind cannot carry.

The schema holds the fields of every kind together, because a record is one file. This module
turns that one schema into one rule per kind, so a consumer record cannot carry a hockey-model
baseline and a confirmation record cannot claim a consumer. ``hockey_model experiments check``
and every run apply these rules.
"""

from __future__ import annotations

from hockey_model.experiments.models import (
    CONSUMER,
    ConsumerResult,
    ExperimentRecord,
    validate_against_schema,
)
from hockey_model.experiments.schemas import CONFIRMATION_FIELDS, EXPERIMENT_SCHEMA
from hockey_model.experiments.spend import consumer_problems
from hockey_model.types import HockeyModelError

# The fields that a consumer record must carry and a hockey-model record must not.
CONSUMER_ONLY_FIELDS = ("consumer", "model_version")
# The fields that only a hockey-model record reads. A confirmation record scores a candidate
# against a live fit, so it needs each of these. ``selection_folds`` and ``expected_effect``
# stay optional for it, and mean nothing for a consumer look.
CONFIRMATION_ONLY_FIELDS = (*CONFIRMATION_FIELDS, "selection_folds", "expected_effect")


def kind_problems(record: ExperimentRecord) -> list[str]:
    """Return why ``record`` breaks the field rule of its cohort kind, one message per break."""
    if record.cohort == CONSUMER:
        return _consumer_problems(record)
    problems = [
        f"'{field}' must not appear in a {record.cohort} record; only a consumer look states "
        "its own protocol and its own games"
        for field in CONSUMER_ONLY_FIELDS
        if getattr(record, field) is not None
    ]
    problems.extend(
        f"a {record.cohort} record needs the field {field!r} and a value for it"
        for field in CONFIRMATION_FIELDS
        if getattr(record, field) in (None, ())
    )
    problems.extend(_result_problems(record))
    return problems


def _consumer_problems(record: ExperimentRecord) -> list[str]:
    """Return why a consumer record carries a hockey-model field, or breaks its own rule."""
    problems = [
        f"'{field}' must not appear in a consumer record; a consumer look has no hockey-model "
        "baseline and promotes no feature"
        for field in CONFIRMATION_ONLY_FIELDS
        if getattr(record, field) not in (None, ())
    ]
    problems.extend(
        f"a consumer record needs the field {field!r}"
        for field in CONSUMER_ONLY_FIELDS
        if getattr(record, field) is None
    )
    problems.extend(consumer_problems(record))
    return problems


def _result_problems(record: ExperimentRecord) -> list[str]:
    """Return why the result shape does not belong to the record kind.

    Both directions of the rule are here. The games result is the interval of a hockey-model
    run, and only a confirmation record earns one. The consumer result is the link and the hash
    that the other repository reports, and only a consumer record holds one. Without the
    non-consumer direction, a confirmation record with a consumer result holds no interval, so
    every check that reads one skips the record without a message.
    """
    if record.cohort == CONSUMER or record.result is None:
        return []
    if isinstance(record.result, ConsumerResult):
        return [
            f"a {record.cohort} record needs the interval of a hockey-model run, not the link "
            "and the sha256 of a consumer look; a consumer result belongs to a consumer record"
        ]
    return []


def validate_kind(record: ExperimentRecord) -> None:
    """Raise when ``record`` breaks the schema or a rule of its cohort kind."""
    validate_against_schema(record, EXPERIMENT_SCHEMA, "EXPERIMENT_SCHEMA")
    problems = kind_problems(record)
    if problems:
        raise HockeyModelError(f"experiment {record.id!r}: {'; '.join(problems)}")
