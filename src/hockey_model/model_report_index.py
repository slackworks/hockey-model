"""The index of a ``model-reports-DATE`` release: one entry for each published build (#453).

The write job of the workflow adds an entry with ``jq``, because it runs no package code. This
module makes that entry, and it rebuilds an index from the report files of a release.
Design: docs/design/model-report.md, "Releases and names".
"""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from hockey_model.json_hash import json_sha256
from hockey_model.json_schema import packaged_schema, read_json_object, validate_json
from hockey_model.model_report import check_model_report, model_report_file
from hockey_model.types import HockeyModelError

MODEL_REPORT_INDEX_SCHEMA_FILE = "model_report_index.schema.json"
INDEX_SCHEMA_VERSION = 1
_GAME_FIELDS = ("game_id", "content_sha256", "as_of", "made_after_start", "start_utc")


def header_sha256(report: Mapping[str, Any]) -> str:
    """Return the hash of everything in ``report`` outside its games and its build time.

    ``score_day`` counts only as present or null. Its read time moves on every refresh, and a
    hash of the time would publish a new build each hour.
    """
    header = {k: v for k, v in report.items() if k not in ("games", "generated_at")}
    header["score_day"] = report.get("score_day") is not None
    return json_sha256(header)


def index_entry(report: Mapping[str, Any], data: bytes) -> dict[str, Any]:
    """Return the index entry of one build. ``data`` is the bytes of its file."""
    return {
        "file": model_report_file(report),
        "sha256": hashlib.sha256(data).hexdigest(),
        "generated_at": report["generated_at"],
        "schema_version": report["schema_version"],
        "code_sha": report["models"]["win"]["code_sha"],
        "header_sha256": header_sha256(report),
        "games": [{key: game[key] for key in _GAME_FIELDS} for game in report["games"]],
    }


def check_model_report_index(index: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``index`` matches the model report index schema."""
    schema = packaged_schema(MODEL_REPORT_INDEX_SCHEMA_FILE)
    validate_json(index, schema, MODEL_REPORT_INDEX_SCHEMA_FILE)


def add_build(
    index: Mapping[str, Any] | None, day: str, entry: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the index of ``day`` with ``entry`` added, oldest build first.

    An entry of the same file name is replaced. No other build is dropped.
    """
    builds: list[Mapping[str, Any]] = []
    if index is not None:
        check_model_report_index(index)
        if index["date"] != day:
            raise HockeyModelError(
                f"model report index of {index['date']} cannot take a build of {day}; "
                "pass the index of the same day"
            )
        builds = [b for b in index["builds"] if b["file"] != entry["file"]]
    builds.append(entry)
    builds.sort(key=lambda build: (build["generated_at"], build["file"]))
    result = {"schema_version": INDEX_SCHEMA_VERSION, "date": day, "builds": builds}
    check_model_report_index(result)
    return result


def newest_build(index: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the build with the latest ``generated_at``."""
    return max(index["builds"], key=lambda build: build["generated_at"])


def rebuild_index(day: date, files: Sequence[Path]) -> dict[str, Any] | None:
    """Return the index of the report ``files`` of ``day``, or ``None`` when there is none.

    A file that fails the schema, or whose name or date does not match its content, raises. A
    wrong entry would let a later build revise a game that already started.
    """
    index: dict[str, Any] | None = None
    for path in files:
        report = read_json_object(path, "model-report-reindex", "model report")
        check_model_report(report)
        if report["date"] != day.isoformat() or model_report_file(report) != path.name:
            raise HockeyModelError(
                f"model-report-reindex: {path.name} holds the build {model_report_file(report)} "
                f"of {report['date']}, so it does not belong to {day} under that name; "
                "delete the asset from the release, then run the workflow again"
            )
        index = add_build(index, day.isoformat(), index_entry(report, path.read_bytes()))
    return index
