"""Data models for experiment registry records.

Each record describes one experiment: a hypothesis, the data it uses,
and the criteria for promoting or rejecting it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from hockey_model.json_schema import validate_json
from hockey_model.types import HockeyModelError

# Status values a record can hold.
STATUS_REGISTERED = "registered"
STATUS_REJECTED = "rejected"
STATUS_INCONCLUSIVE = "inconclusive"
STATUS_PROMOTED = "promoted"
# A withdrawn record never ran and never will. It keeps its place in the history, spends no look,
# holds no result, and cannot return to another status.
STATUS_WITHDRAWN = "withdrawn"
VALID_STATUSES = (
    STATUS_REGISTERED,
    STATUS_REJECTED,
    STATUS_INCONCLUSIVE,
    STATUS_PROMOTED,
    STATUS_WITHDRAWN,
)
# The statuses that only a result earns, so only a confirmation run may hold one.
RESULT_STATUSES = (STATUS_REJECTED, STATUS_INCONCLUSIVE, STATUS_PROMOTED)

# The cohort names. A confirmation look and a consumer look read the same games, so both spend
# games, and a later look starts after the latest cutoff of either. An exploration look reads
# seasons that are already spent, so it spends no game. Design: docs/design/promotion-bar.md
EXPLORATION = "exploration"
CONFIRMATION = "confirmation"
CONSUMER = "consumer"
SPENDING_COHORTS = (CONFIRMATION, CONSUMER)

# Immutable fields that must not change after registration.
IMMUTABLE_FIELDS = (
    "id",
    "title",
    "hypothesis",
    "cohort",
    "data_cutoff",
    "primary_metric",
    "baseline",
    "selection_folds",
    "min_games",
    "expected_effect",
    "promotion_criterion",
    "failure_outcome",
    "candidate_features",
    "look_number",
    "consumer",
    "model_version",
)
# The fields of a consumer record, which are frozen like the fields of a confirmation record.
# A consumer look is frozen the same way: the games it reads, the protocol it runs, and the
# model it scores. Only ``status`` and ``result`` may change after registration.
CONSUMER_FIELDS = (
    "id",
    "title",
    "hypothesis",
    "cohort",
    "data_cutoff",
    "consumer",
    "model_version",
)


@dataclass(frozen=True, slots=True)
class _Baseline:
    """The live fit used as a baseline for comparison."""

    fit_id: int
    commit: str


@dataclass(frozen=True, slots=True)
class _Consumer:
    """The outside look that reads the games, and the files it froze before it read them."""

    repository: str
    issue: str
    protocol: str
    protocol_sha256: str
    game_manifest: str
    game_manifest_sha256: str


@dataclass(frozen=True, slots=True)
class _Result:
    """The result of one confirmation look: the interval, and the per-game file it came from."""

    games: int
    difference: float
    interval: tuple[float, float]
    csv_path: str
    csv_hash: str


# The key sets of the two result shapes. Every key of a shape is required, and a result that
# holds keys of both shapes is refused, so the schema and this dispatch agree.
_RESULT_KEYS = {
    "games": frozenset({"games", "difference", "interval", "csv_path", "csv_hash"}),
    "consumer": frozenset({"link", "sha256"}),
}


@dataclass(frozen=True, slots=True)
class ConsumerResult:
    """The result of one consumer look: a link to it, and its hash.

    The other repository scored the games against a market price, and no price enters
    hockey-model. The record keeps the proof of what the look reported, not the report.
    """

    link: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ExperimentRecord:
    """One experiment record.

    Immutable fields cannot change after registration.
    Only ``status`` and ``result`` may be updated after registration.

    The confirmation fields apply to a confirmation record only, and the consumer fields apply
    to a consumer record only. Each kind leaves the fields of the other kind unset.
    """

    id: str
    title: str
    hypothesis: str
    cohort: str
    # The last day of data the candidate used. Meaning: docs/design/promotion-bar.md
    data_cutoff: str
    status: str
    primary_metric: str | None = None
    baseline: _Baseline | None = None
    selection_folds: list[tuple[int, int]] | None = None
    min_games: int | None = None
    expected_effect: float | None = None
    promotion_criterion: str | None = None
    failure_outcome: str | None = None
    candidate_features: tuple[str, ...] = ()
    look_number: int | None = None
    # The game manifest that the consumer froze. Each line names the model_version, the game id,
    # and the start time that the consumer predicted.
    consumer: _Consumer | None = None
    model_version: str | None = None
    result: _Result | ConsumerResult | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a dict for JSON storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExperimentRecord:
        """Deserialize from a dict loaded from JSON.

        Does not mutate the input dict. Raises ``HockeyModelError`` when a field has
        the wrong shape, so a bad record never escapes as a bare ``TypeError``.
        """
        try:
            return cls(**_typed_fields(data))
        except (TypeError, ValueError) as exc:
            raise HockeyModelError(f"cannot build a record from {data!r}: {exc}") from exc

    @classmethod
    def load(cls, path: Path) -> ExperimentRecord:
        """Load a record from a JSON file."""
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise HockeyModelError(f"cannot read {path}: {exc}") from exc
        return record_from_text(text, str(path))

    def save(self, path: Path) -> None:
        """Save this record to a JSON file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = json.dumps(asdict(self), indent=2, ensure_ascii=False, allow_nan=False)
        except ValueError as exc:
            raise HockeyModelError(
                f"cannot save {self.id} to {path}: {exc}; replace NaN and Infinity with a number"
            ) from exc
        path.write_text(text + "\n", encoding="utf-8")


def _typed_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Convert the nested JSON values of a record to their dataclass types."""
    work = dict(data)
    if isinstance(work.get("baseline"), dict):
        work["baseline"] = _Baseline(**work["baseline"])
    if isinstance(work.get("consumer"), dict):
        work["consumer"] = _Consumer(**work["consumer"])
    if isinstance(work.get("result"), dict):
        work["result"] = _result_of(work["result"])
    if work.get("selection_folds") is not None:
        folds = _as_tuple(work["selection_folds"], "selection_folds")
        work["selection_folds"] = [_as_tuple(f, "selection_folds item") for f in folds]
    if work.get("candidate_features") is not None:
        work["candidate_features"] = _as_tuple(work["candidate_features"], "candidate_features")
    return work


def _result_of(result: dict[str, Any]) -> _Result | ConsumerResult:
    """Return the result of a record as its own type, from the keys that it holds.

    The keys name the type, because each shape has one fixed key set. A result with a key of
    neither shape, or with keys of both, is an error: the schema refuses it too.
    """
    fields = dict(result)
    if fields.keys() == _RESULT_KEYS["consumer"]:
        return ConsumerResult(**fields)
    if fields.keys() != _RESULT_KEYS["games"]:
        raise TypeError(
            f"result must hold {sorted(_RESULT_KEYS['games'])} or "
            f"{sorted(_RESULT_KEYS['consumer'])}, got {sorted(fields)}"
        )
    fields["interval"] = _as_tuple(fields["interval"], "result.interval")
    return _Result(**fields)


def confirmation_result(result: _Result | ConsumerResult | None) -> _Result | None:
    """Return the result of a confirmation look, or None when the result is of another kind.

    A consumer result holds a link and a hash, and it carries none of the fields of a
    confirmation interval. A caller that reads the interval asks for it here, so it never
    reads a field that its record kind does not have.
    """
    return result if isinstance(result, _Result) else None


def _as_tuple(value: Any, name: str) -> tuple[Any, ...]:
    """Return a JSON array as a tuple. A string is not an array of characters."""
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{name} must be an array, got {type(value).__name__}")
    return tuple(value)


def record_from_text(text: str, source: str) -> ExperimentRecord:
    """Build a record from JSON text. ``source`` names where the text came from."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HockeyModelError(f"invalid JSON in {source}: {exc}") from exc
    if not isinstance(data, dict):
        raise HockeyModelError(
            f"read {source}: a record must be a JSON object, got a {type(data).__name__}"
        )
    return ExperimentRecord.from_dict(data)


def validate_against_schema(
    record: ExperimentRecord | Mapping[str, Any],
    schema: Mapping[str, Any],
    schema_name: str = "schema",
) -> None:
    """Validate a record, or its dict, against a JSON Schema. See ``validate_json``."""
    data = record.to_dict() if isinstance(record, ExperimentRecord) else record
    validate_json(data, schema, schema_name)
