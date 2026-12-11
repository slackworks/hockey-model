"""Tests for what one build of the model report publishes (#453).

The rules are those of docs/design/model-report.md, "Immutability and revisions".
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from model_report_support import (
    AHEAD,
    DAY,
    LATER,
    PAST,
    model_game,
    model_report,
    save_report,
)

from hockey_model import model_report_publish as publish
from hockey_model.model_report_index import add_build, check_model_report_index, index_entry
from hockey_model.model_report_publish import prepare_publish
from hockey_model.types import HockeyModelError


def _index(*reports: dict[str, Any]) -> dict[str, Any] | None:
    index = None
    for report in reports:
        index = add_build(index, DAY, index_entry(report, b"published"))
    return index


def _prepare(
    tmp_path: Path, built: dict[str, Any], *published: dict[str, Any], rebuilt: bool = False
) -> dict[str, Any]:
    report = save_report(built, tmp_path / "built")
    index = _index(*published)
    index_path = None
    if index is not None:
        index_path = tmp_path / "index.json"
        index_path.write_text(json.dumps(index), encoding="utf-8")
    return prepare_publish(report, index_path, tmp_path / "out", rebuilt=rebuilt)


def _out(tmp_path: Path, name: str) -> Any:
    return json.loads((tmp_path / "out" / name).read_text(encoding="utf-8"))


def _published_ids(tmp_path: Path, payload: dict[str, Any]) -> list[int]:
    return [g["game_id"] for g in _out(tmp_path, payload["file"])["games"]]


def _later(*games: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return model_report(*games, generated_at=LATER, **fields)


def test_the_first_build_of_a_day_publishes_every_game(tmp_path: Path) -> None:
    late = model_game(2, start_utc=PAST, made_after_start=True)
    payload = _prepare(tmp_path, model_report(model_game(1), late))
    assert payload["publish"] is True
    assert payload["reason"] == "first-build"
    assert _published_ids(tmp_path, payload) == [1, 2]


def test_the_handoff_holds_the_file_its_entry_and_their_sums(tmp_path: Path) -> None:
    payload = _prepare(tmp_path, model_report(model_game()))
    out = tmp_path / "out"
    data = (out / payload["file"]).read_bytes()
    entry = _out(tmp_path, "entry.json")
    assert entry == index_entry(_out(tmp_path, payload["file"]), data)
    check_model_report_index(add_build(None, DAY, entry))
    sums = (out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert sums == [
        f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}"
        for name in (payload["file"], "entry.json")
    ]
    assert not (out / "index-rebuilt.json").exists()


def test_a_rebuilt_index_goes_with_the_handoff(tmp_path: Path) -> None:
    first = model_report(model_game())
    payload = _prepare(tmp_path, _later(model_game()), first, rebuilt=True)
    # The write job must upload the index even when the build adds nothing.
    assert payload["publish"] is False
    assert _out(tmp_path, "index-rebuilt.json") == _index(first)
    sums = (tmp_path / "out" / "SHA256SUMS").read_text(encoding="utf-8")
    assert sums.endswith("  index-rebuilt.json\n")
    assert not (tmp_path / "out" / "entry.json").exists()


def test_an_unchanged_build_publishes_nothing(tmp_path: Path) -> None:
    payload = _prepare(tmp_path, _later(model_game()), model_report(model_game()))
    assert payload == {
        "publish": False,
        "reason": "unchanged",
        "file": None,
        "games": 1,
        "left_out": 0,
    }
    assert list((tmp_path / "out").iterdir()) == []


@pytest.mark.parametrize(
    ("built", "reason"),
    [
        (_later(model_game(1, expected_goals=None), model_game(2)), "changed-game"),
        (_later(model_game(1), model_game(2), model_game(3)), "new-game"),
        (_later(model_game(1)), "game-left"),
        (_later(model_game(1), model_game(2), level=0.9), "header-changed"),
    ],
)
def test_a_change_publishes_the_build(tmp_path: Path, built: dict[str, Any], reason: str) -> None:
    payload = _prepare(tmp_path, built, model_report(model_game(1), model_game(2)))
    assert (payload["publish"], payload["reason"]) == (True, reason)


def test_a_game_is_compared_with_its_newest_entry(tmp_path: Path) -> None:
    revised = model_game(1, expected_goals=None)
    built = model_report(revised, generated_at="2026-11-04T22:20:13.000000+00:00")
    payload = _prepare(tmp_path, built, model_report(model_game(1)), _later(revised))
    assert payload["reason"] == "unchanged"


def test_a_game_that_returns_after_it_left_publishes_again(tmp_path: Path) -> None:
    """The newest file without a game says that it left, even when an older file holds it."""
    first = model_report(model_game(1), model_game(2))
    left = _later(model_game(1))
    built = model_report(
        model_game(1), model_game(2), generated_at="2026-11-04T22:20:13.000000+00:00"
    )
    payload = _prepare(tmp_path, built, first, left)
    assert (payload["publish"], payload["reason"]) == (True, "new-game")


def test_a_build_older_than_the_newest_publishes_nothing(tmp_path: Path) -> None:
    """A newer file always answers a lookup first, so an older file only adds noise."""
    newest = _later(model_game(1), model_game(2))
    older = model_report(model_game(1), model_game(3))
    payload = _prepare(tmp_path, older, newest)
    assert (payload["publish"], payload["reason"]) == (False, "unchanged")


def test_a_started_game_with_an_entry_is_left_out(tmp_path: Path) -> None:
    """No build corrects a number after puck drop."""
    first = model_report(model_game(1, start_utc=PAST), model_game(2))
    started = model_game(1, start_utc=PAST, made_after_start=True, expected_goals=None)
    payload = _prepare(tmp_path, _later(started, model_game(2, expected_goals=None)), first)
    assert payload["reason"] == "changed-game"
    assert (payload["games"], payload["left_out"]) == (1, 1)
    assert _published_ids(tmp_path, payload) == [2]


def test_a_started_game_with_no_entry_gets_one_late_entry(tmp_path: Path) -> None:
    late = model_game(3, start_utc=PAST, made_after_start=True)
    payload = _prepare(tmp_path, _later(model_game(1), late), model_report(model_game(1)))
    assert payload["reason"] == "new-game"
    assert _published_ids(tmp_path, payload) == [1, 3]


def test_a_started_game_that_leaves_the_list_changes_nothing(tmp_path: Path) -> None:
    first = model_report(model_game(1, start_utc=PAST), model_game(2))
    payload = _prepare(tmp_path, _later(model_game(2)), first)
    assert payload["publish"] is False


def test_a_build_with_every_entry_left_out_publishes_nothing(tmp_path: Path) -> None:
    started = model_game(1, start_utc=PAST, made_after_start=True)
    first = model_report(model_game(1, start_utc=PAST))
    payload = _prepare(tmp_path, _later(started, level=0.9), first)
    assert (payload["publish"], payload["games"]) == (False, 0)


def test_a_day_whose_last_game_left_publishes_an_empty_build(tmp_path: Path) -> None:
    payload = _prepare(tmp_path, _later(), model_report(model_game(1, start_utc=AHEAD)))
    assert (payload["publish"], payload["reason"]) == (True, "game-left")
    assert _published_ids(tmp_path, payload) == []


def test_a_game_that_left_the_day_needs_a_score_day_read_to_be_recorded(tmp_path: Path) -> None:
    """A store that nobody read shows no game, so a build must not say that a game left."""
    first = model_report(model_game(1, start_utc=PAST), model_game(2))
    started = model_game(1, start_utc=PAST, made_after_start=True)
    built = _later(started, score_day=None)
    with pytest.raises(HockeyModelError, match="a game left the day.*score_day"):
        _prepare(tmp_path, built, first)
    assert not (tmp_path / "out").exists()


def test_an_empty_build_with_no_score_day_read_is_refused(tmp_path: Path) -> None:
    with pytest.raises(HockeyModelError, match="score_day"):
        _prepare(tmp_path, model_report(score_day=None))


def test_a_build_that_fails_a_check_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(HockeyModelError, match="appears twice"):
        _prepare(tmp_path, model_report(model_game(1), model_game(1)))
    assert not (tmp_path / "out").exists()


def test_an_entry_that_fails_the_index_schema_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report schema and the index schema are two files, and check 2 holds them together."""
    good = publish.index_entry

    def bad(report: dict[str, Any], data: bytes) -> dict[str, Any]:
        return {**good(report, data), "code_sha": "not a commit"}

    monkeypatch.setattr(publish, "index_entry", bad)
    with pytest.raises(HockeyModelError, match="model_report_index.schema.json"):
        _prepare(tmp_path, model_report(model_game()))
    assert not (tmp_path / "out").exists()


def test_an_index_of_another_day_is_refused(tmp_path: Path) -> None:
    report = save_report(model_report(model_game()), tmp_path)
    index = tmp_path / "index.json"
    other = add_build(None, "2026-11-05", index_entry(model_report(), b"x"))
    index.write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(HockeyModelError, match="2026-11-05"):
        prepare_publish(report, index, tmp_path / "out", rebuilt=False)


# Each example writes files and checks two schemas.
@settings(max_examples=25, deadline=None)
@given(
    published=st.sets(st.integers(1, 6)),
    built=st.dictionaries(st.integers(1, 6), st.booleans(), max_size=6),
)
def test_no_published_started_game_is_ever_built_again(
    tmp_path_factory: pytest.TempPathFactory, published: set[int], built: dict[int, bool]
) -> None:
    tmp_path = tmp_path_factory.mktemp("rule2")
    first = model_report(*(model_game(i) for i in sorted(published)))
    games = [
        model_game(i, made_after_start=started, start_utc=PAST if started else AHEAD)
        for i, started in sorted(built.items())
    ]
    payload = _prepare(tmp_path, _later(*games), *([first] if published else []))
    if payload["publish"]:
        kept = set(_published_ids(tmp_path, payload))
        assert kept == {i for i, started in built.items() if not started or i not in published}
