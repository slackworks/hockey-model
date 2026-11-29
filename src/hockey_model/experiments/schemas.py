"""The JSON Schemas used by the experiment registry.

The schemas are Python constants, not files on disk. The checker then works
whatever the working directory is, and a test does not need a copy of the
registry directory. Records still live in ``experiments/`` in the repository.

The schemas follow JSON Schema Draft 2020-12, and ``models.py`` checks them with jsonschema.
The validator matches a ``pattern`` against the whole string and refuses a keyword or a format
that it would skip.
"""

from __future__ import annotations

from typing import Any

from hockey_model.experiments.looks import MAX_LOOKS
from hockey_model.experiments.models import VALID_STATUSES

# A record id is a four-digit number and a slug. The number is the record's slot in the registry.
RECORD_ID_PATTERN = "^[0-9]{4}-[a-z0-9][a-z0-9-]*$"
# fromisoformat also reads 20261031 and 2026-W44-6, which are not the registered form.
DATE_PATTERN = "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
# A model version is the sixteen hex digits that hockey_model.model_version writes.
VERSION_PATTERN = "^[0-9a-f]{16}$"
SHA256_PATTERN = "^[0-9a-f]{64}$"
# The shape of an https URL. The pattern matches the whole string, so the character class must
# cover the body. The rule that picks the right repository is in spend.consumer_problems.
HTTPS_URL_PATTERN = "^https://[!#-;=?-~]+$"
# One line of a consumer game manifest: the model version, the game id, and the UTC start.
MANIFEST_LINE_PATTERN = (
    f"{VERSION_PATTERN[:-1]} [0-9]{{1,10}} [0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T"
    "[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
)

# The fields that every record carries, whatever its cohort.
_COMMON_FIELDS = ["id", "title", "hypothesis", "cohort", "data_cutoff", "status"]
# The fields that a confirmation or an exploration record carries. A consumer record has no
# hockey-model baseline and no candidate feature. The checker enforces this list per kind:
# src/hockey_model/experiments/kind.py
CONFIRMATION_FIELDS = [
    "primary_metric",
    "baseline",
    "min_games",
    "candidate_features",
    "look_number",
    "promotion_criterion",
    "failure_outcome",
]

EXPERIMENT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": _COMMON_FIELDS,
    "properties": {
        "id": {"type": "string", "pattern": RECORD_ID_PATTERN},
        "title": {"type": "string"},
        "hypothesis": {"type": "string"},
        "cohort": {"type": "string", "enum": ["exploration", "confirmation", "consumer"]},
        "data_cutoff": {
            "type": "string",
            "format": "date",
            "pattern": DATE_PATTERN,
        },
        "primary_metric": {"type": ["string", "null"]},
        "baseline": {
            "type": ["object", "null"],
            "required": ["fit_id", "commit"],
            "properties": {"fit_id": {"type": "integer"}, "commit": {"type": "string"}},
        },
        "selection_folds": {
            "type": ["array", "null"],
            "items": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        },
        "min_games": {"type": ["integer", "null"], "minimum": 1},
        "candidate_features": {"type": ["array", "null"], "items": {"type": "string"}},
        "look_number": {"type": ["integer", "null"], "minimum": 1, "maximum": MAX_LOOKS},
        "expected_effect": {"type": ["number", "null"]},
        "promotion_criterion": {"type": ["string", "null"]},
        "failure_outcome": {"type": ["string", "null"]},
        "consumer": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "required": [
                "repository",
                "issue",
                "protocol",
                "protocol_sha256",
                "game_manifest",
                "game_manifest_sha256",
            ],
            "properties": {
                "repository": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"},
                "issue": {"type": "string", "pattern": HTTPS_URL_PATTERN},
                "protocol": {"type": "string"},
                "protocol_sha256": {"type": "string", "pattern": SHA256_PATTERN},
                "game_manifest": {"type": "string"},
                "game_manifest_sha256": {"type": "string", "pattern": SHA256_PATTERN},
            },
        },
        "model_version": {"type": ["string", "null"], "pattern": VERSION_PATTERN},
        "status": {
            "type": "string",
            "enum": list(VALID_STATUSES),
        },
        "result": {
            "oneOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["games", "difference", "interval", "csv_path", "csv_hash"],
                    "properties": {
                        "games": {"type": "integer", "minimum": 0},
                        "difference": {"type": "number"},
                        "interval": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 2,
                            "maxItems": 2,
                        },
                        "csv_path": {"type": "string"},
                        "csv_hash": {"type": "string", "pattern": SHA256_PATTERN},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["link", "sha256"],
                    "properties": {
                        "link": {"type": "string", "pattern": HTTPS_URL_PATTERN},
                        "sha256": {"type": "string", "pattern": SHA256_PATTERN},
                    },
                },
            ],
        },
    },
}

CHECK_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["ok", "records", "errors", "notes"],
    "properties": {
        "ok": {"type": "boolean"},
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "valid"],
                "properties": {
                    "id": {"type": "string"},
                    "valid": {"type": "boolean"},
                    "status": {"type": "string"},
                    "error": {"type": "string"},
                    "has_result": {"type": "boolean"},
                    "registration_commit": {"type": "string"},
                    "immutability": {"type": "string"},
                },
            },
        },
        "errors": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
}
