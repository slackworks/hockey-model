"""What one build of the model report publishes, as files for the write job (#453).

The job that builds the report has no write token. It drops the games that the release already
settles, runs the checks, and writes the report, its index entry, and their SHA-256 sums.
``scripts/publish-model-report.sh`` then publishes them with no package code. Design:
docs/design/model-report.md, "Publish and archive".
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hockey_model.forecast.files import write_once
from hockey_model.json_schema import read_json_object
from hockey_model.model_report import model_report_file
from hockey_model.model_report_checks import check_upload
from hockey_model.model_report_index import (
    add_build,
    check_model_report_index,
    header_sha256,
    index_entry,
    newest_build,
)
from hockey_model.types import HockeyModelError

ENTRY_FILE = "entry.json"
REBUILT_INDEX_FILE = "index-rebuilt.json"
SUMS_FILE = "SHA256SUMS"


def _json_bytes(document: Mapping[str, Any]) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _read_index(path: Path | None, day: str) -> dict[str, Any] | None:
    if path is None:
        return None
    index = read_json_object(path, "model-report-prepare", "model report index")
    check_model_report_index(index)
    if index["date"] != day:
        raise HockeyModelError(
            f"model-report-prepare: the index {path} is for {index['date']}, not {day}; "
            "pass the index of the release day"
        )
    return index


def _unsettled(report: Mapping[str, Any], index: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return ``report`` without each started game that a build already published."""
    builds = [] if index is None else index["builds"]
    published = {game["game_id"] for build in builds for game in build["games"]}
    games = [
        game
        for game in report["games"]
        if not (game["made_after_start"] and game["game_id"] in published)
    ]
    return {**report, "games": games}


def _game_left(report: Mapping[str, Any], index: Mapping[str, Any]) -> bool:
    """Say whether a game of the newest build that has not started left the day."""
    listed = {game["game_id"] for game in report["games"]}
    return any(
        game["game_id"] not in listed and game["start_utc"] > report["generated_at"]
        for game in newest_build(index)["games"]
    )


def _game_change(view: Mapping[str, Any], index: Mapping[str, Any]) -> str | None:
    """Return why a game of ``view`` differs from the newest published build, or ``None``.

    The newest build holds every game that had not started, so a game that it lacks left the day
    and is new again, even when an older build holds it with the same numbers.
    """
    newest = {game["game_id"]: game["content_sha256"] for game in newest_build(index)["games"]}
    for game in view["games"]:
        if game["game_id"] not in newest:
            return "new-game"
        if newest[game["game_id"]] != game["content_sha256"]:
            return "changed-game"
    return None


def _change(
    report: Mapping[str, Any], view: Mapping[str, Any], index: Mapping[str, Any] | None
) -> str | None:
    """Return why ``view`` is published, or ``None`` when it adds nothing to the release."""
    if index is None:
        return "first-build"
    # A newer file answers every lookup first, so an older build adds nothing to the release.
    if report["generated_at"] < newest_build(index)["generated_at"]:
        return None
    if _game_left(report, index):
        return "game-left"
    # A build with every entry left out has no number to publish.
    if report["games"] and not view["games"]:
        return None
    if header_sha256(view) != newest_build(index)["header_sha256"]:
        return "header-changed"
    return _game_change(view, index)


def _write_handoff(out_dir: Path, files: Mapping[str, bytes]) -> None:
    """Write each file, then the sums that the write job checks."""
    for name, data in files.items():
        write_once(out_dir / name, data)
    sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items())
    if files:
        write_once(out_dir / SUMS_FILE, sums.encode("utf-8"))


def prepare_publish(
    report_path: Path, index_path: Path | None, out_dir: Path, *, rebuilt: bool
) -> dict[str, Any]:
    """Check the built report of ``report_path`` and write what the release gets to ``out_dir``.

    ``index_path`` is the index of the release, or ``None`` when the day has no release.
    ``rebuilt`` says that the index was rebuilt from the files, so the write job must upload it.
    A report that fails a check writes nothing.
    """
    report = read_json_object(report_path, "model-report-prepare", "model report")
    check_upload(report, report_path.name)
    index = _read_index(index_path, report["date"])
    view = _unsettled(report, index)
    reason = _change(report, view, index)
    files: dict[str, bytes] = {}
    name = None
    if reason is not None:
        name = model_report_file(view)
        if not view["games"] and report.get("score_day") is None:
            # Without a read of the score day, a store that nobody read also shows no game.
            raise HockeyModelError(
                f"model-report-prepare: a game left the day, and no read of the score day proves "
                f"that {name} is complete (score_day is null); the next refresh that reads the "
                "score day lets the build publish"
            )
        check_upload(view, name)
        data = _json_bytes(view)
        entry = index_entry(view, data)
        # Check 2: the index that the write job builds from this entry must pass its schema.
        add_build(index, report["date"], entry)
        files = {name: data, ENTRY_FILE: _json_bytes(entry)}
    if rebuilt and index is not None:
        files[REBUILT_INDEX_FILE] = _json_bytes(index)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_handoff(out_dir, files)
    return {
        "publish": reason is not None,
        "reason": reason or "unchanged",
        "file": name,
        "games": len(view["games"]),
        "left_out": len(report["games"]) - len(view["games"]),
    }
