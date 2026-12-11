"""Tests for the index of the model report builds of one day (#453)."""

import hashlib
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from model_report_support import (
    DAY,
    GENERATED,
    LATER,
    SHA,
    model_game,
    model_report,
    save_report,
)

from hockey_model.model_report_index import (
    add_build,
    check_model_report_index,
    header_sha256,
    index_entry,
    newest_build,
    rebuild_index,
)
from hockey_model.types import HockeyModelError

_DATE = date.fromisoformat(DAY)


def _entry(report: dict[str, Any]) -> dict[str, Any]:
    return index_entry(report, b"bytes of the file")


def test_an_entry_names_the_file_its_hashes_and_each_game() -> None:
    game = model_game()
    entry = _entry(model_report(game))
    assert entry["file"] == f"model-report-{DAY}-202013Z.json"
    assert entry["sha256"] == hashlib.sha256(b"bytes of the file").hexdigest()
    assert entry["generated_at"] == GENERATED
    assert entry["schema_version"] == 1
    assert entry["code_sha"] == SHA
    assert entry["games"] == [
        {
            "game_id": game["game_id"],
            "content_sha256": game["content_sha256"],
            "as_of": game["as_of"],
            "made_after_start": False,
            "start_utc": game["start_utc"],
        }
    ]
    check_model_report_index(add_build(None, DAY, entry))


def test_the_header_hash_ignores_the_games_and_the_times_of_a_build() -> None:
    """A refresh moves the score-day read time, and that alone must add no build."""
    first = model_report(model_game())
    second = model_report(generated_at=LATER, score_day={"read_at": LATER})
    assert header_sha256(first) == header_sha256(second)


@pytest.mark.parametrize(
    "change",
    [
        {"level": 0.9},
        {"credits": ["a source"]},
        {"limitations": ["a limit"]},
        {"training_gaps": ["a gap"]},
        {"models": {"win": {"version": "f" * 16}}},
        {"score_day": None},
    ],
)
def test_the_header_hash_covers_everything_else(change: dict[str, Any]) -> None:
    assert header_sha256(model_report()) != header_sha256(model_report(**change))


def test_add_build_keeps_every_build_oldest_first() -> None:
    late = _entry(model_report(generated_at=LATER))
    early = _entry(model_report())
    index = add_build(add_build(None, DAY, late), DAY, early)
    assert [b["generated_at"] for b in index["builds"]] == [GENERATED, LATER]
    assert newest_build(index) == late


def test_add_build_replaces_the_entry_of_the_same_file() -> None:
    report = model_report()
    index = add_build(None, DAY, index_entry(report, b"old"))
    index = add_build(index, DAY, index_entry(report, b"new"))
    assert [b["sha256"] for b in index["builds"]] == [hashlib.sha256(b"new").hexdigest()]


def test_add_build_refuses_the_index_of_another_day() -> None:
    index = add_build(None, DAY, _entry(model_report()))
    with pytest.raises(HockeyModelError, match="2026-11-05"):
        add_build(index, "2026-11-05", _entry(model_report()))


def test_an_index_with_an_unknown_field_is_refused() -> None:
    entry = {**_entry(model_report()), "note": "extra"}
    with pytest.raises(HockeyModelError, match="note"):
        add_build(None, DAY, entry)


def test_rebuild_reads_each_file_of_the_release(tmp_path: Path) -> None:
    first = save_report(model_report(model_game()), tmp_path)
    second = save_report(model_report(model_game(), generated_at=LATER), tmp_path)
    index = rebuild_index(_DATE, [second, first])
    assert index is not None
    assert [b["file"] for b in index["builds"]] == [first.name, second.name]
    assert index["builds"][0]["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()


def test_rebuild_of_a_release_with_no_report_file_gives_no_index() -> None:
    assert rebuild_index(_DATE, []) is None


def test_rebuild_refuses_a_file_under_another_name(tmp_path: Path) -> None:
    path = save_report(model_report(), tmp_path)
    renamed = path.rename(tmp_path / f"model-report-{DAY}-000000Z.json")
    with pytest.raises(HockeyModelError, match="000000Z"):
        rebuild_index(_DATE, [renamed])


def test_rebuild_refuses_a_report_of_another_day(tmp_path: Path) -> None:
    path = save_report(model_report(date="2026-11-05"), tmp_path)
    with pytest.raises(HockeyModelError, match="2026-11-05"):
        rebuild_index(_DATE, [path])
