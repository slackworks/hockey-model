"""The content id of a saved fit, and the checks that refuse a changed or old record (#36)."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

from hockey_model.game_model.basis import feature_basis
from hockey_model.json_hash import json_sha256


def artifact_id_of(features: Sequence[str], through: int | None, weights: Mapping[str, Any]) -> str:
    """Return the SHA-256 of a saved fit record. It holds no save time and no row id."""
    content = {key: value for key, value in weights.items() if key != "artifact_id"}
    record = {"features": list(features), "fit_through_season": through, "weights": content}
    # The round trip makes the record that is saved equal to the record that is read.
    return json_sha256(json.loads(json.dumps(record)))


def check_identity(
    features: Sequence[str], through: int | None, weights: Mapping[str, Any]
) -> None:
    """Raise ``ValueError`` unless a record with provenance is unchanged and fits this code.

    A record with neither an id nor provenance was saved before both existed, and passes.
    """
    saved_id = weights.get("artifact_id")
    provenance = weights.get("provenance")
    if saved_id is None and provenance is None:
        return
    if saved_id is None or provenance is None:
        raise ValueError("the record holds only one of artifact_id and provenance")
    if artifact_id_of(features, through, weights) != saved_id:
        raise ValueError("the record does not match its artifact_id, so it was changed")
    running = json.loads(json.dumps(feature_basis(features)))
    if provenance["basis"] != running:
        raise ValueError(
            "the feature basis of the fit differs from the basis of this code, so the fit and "
            "the code are incompatible"
        )
