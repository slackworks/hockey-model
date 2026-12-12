"""Property tests for the model report publish: the header hash, the index merge, the bytes."""

import hashlib
import json
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from model_report_support import DAY, LATER, model_game, model_report, save_report

from hockey_model.model_report import model_report_file
from hockey_model.model_report_checks import check_upload
from hockey_model.model_report_index import (
    add_build,
    check_model_report_index,
    header_sha256,
    index_entry,
)
from hockey_model.model_report_publish import prepare_publish
from hockey_model.types import HockeyModelError

# The characters of a name that the checks must accept: no control, no direction mark, no surrogate.
_DIRECTION = {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
_NAMES = st.text(
    alphabet=st.characters(
        exclude_categories=("Cc", "Cs"),
        exclude_characters="".join(map(chr, sorted(_DIRECTION))),
    ),
    min_size=1,
    max_size=20,
)
_BAD = st.sampled_from(["\x00", "\n", "\t", "\x1b", "\x7f", "\x85", "؜", "‏", "‮", "⁧"])
_TEXTS = st.lists(st.text(max_size=8), max_size=3)
_HEADER = st.fixed_dictionaries(
    {
        "level": st.sampled_from([0.5, 0.8, 0.9]),
        "credits": _TEXTS,
        "limitations": _TEXTS,
        "training_gaps": _TEXTS,
    }
)
_IDS = st.lists(st.integers(1, 9), unique=True, max_size=4)


def _hours(count: int) -> st.SearchStrategy[list[int]]:
    return st.lists(st.integers(0, 23), min_size=count, max_size=count, unique=True)


def _at(hour: int) -> str:
    return f"{DAY}T{hour:02d}:00:00.000000+00:00"


@given(header=_HEADER, first=_IDS, second=_IDS, read_at=st.sampled_from([LATER, _at(3)]))
def test_the_header_hash_ignores_the_games_and_the_times_of_a_build(
    header: dict[str, Any], first: list[int], second: list[int], read_at: str
) -> None:
    one = model_report(*(model_game(i) for i in first), **header)
    two = model_report(
        *(model_game(i) for i in second),
        generated_at=LATER,
        score_day={"read_at": read_at},
        **header,
    )
    assert header_sha256(one) == header_sha256(two)
    # The order of the keys in the file does not matter either.
    assert header_sha256(dict(reversed(list(one.items())))) == header_sha256(one)


@given(first=_HEADER, second=_HEADER)
def test_a_change_of_any_header_field_changes_the_header_hash(
    first: dict[str, Any], second: dict[str, Any]
) -> None:
    assume(first != second)
    assert header_sha256(model_report(**first)) != header_sha256(model_report(**second))


@settings(max_examples=60)
@given(hours=_hours(4), order=st.permutations(range(4)))
def test_the_order_that_builds_arrive_in_does_not_change_the_index(
    hours: list[int], order: list[int]
) -> None:
    entries = [index_entry(model_report(generated_at=_at(h)), b"x") for h in hours]
    expected = None
    for entry in sorted(entries, key=lambda e: e["generated_at"]):
        expected = add_build(expected, DAY, entry)
    index = None
    for position in order:
        index = add_build(index, DAY, entries[position])
    assert index == expected


@given(hours=_hours(3), repeat=st.integers(0, 2))
def test_adding_a_build_twice_changes_nothing_and_drops_no_other_build(
    hours: list[int], repeat: int
) -> None:
    entries = [index_entry(model_report(generated_at=_at(h)), b"x") for h in hours]
    index = None
    for entry in entries:
        index = add_build(index, DAY, entry)
    again = add_build(index, DAY, entries[repeat])
    assert again == index
    assert {b["file"] for b in again["builds"]} == {e["file"] for e in entries}
    assert [b["generated_at"] for b in again["builds"]] == sorted(
        e["generated_at"] for e in entries
    )


@settings(max_examples=40, deadline=None)
@given(ids=_IDS, variants=st.lists(st.booleans(), min_size=4, max_size=4))
def test_the_index_entry_hashes_the_bytes_that_are_written(
    tmp_path_factory: pytest.TempPathFactory, ids: list[int], variants: list[bool]
) -> None:
    root = tmp_path_factory.mktemp("bytes")
    games = [
        model_game(i, expected_goals=None if variants[n] else model_game()["expected_goals"])
        for n, i in enumerate(ids)
    ]
    report = model_report(*games)
    built = save_report(report, root / "built")
    answer = prepare_publish(built, None, root / "out", rebuilt=False)
    assert answer["publish"] is True
    data = (root / "out" / answer["file"]).read_bytes()
    entry = json.loads((root / "out" / "entry.json").read_text(encoding="utf-8"))
    published = json.loads(data)
    assert published == report
    assert entry == index_entry(published, data)
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    check_model_report_index(add_build(None, DAY, entry))
    assert answer["file"] == model_report_file(published)


def _upload_with_text(position: str, text: str) -> dict[str, Any]:
    """Return a report that holds ``text`` at one place."""
    note = {"kind": "late_run", "team": None, "note": f"a{text}b"}
    goalie = {
        "nhl_id": 2,
        "name": f"A{text}B",
        "status": "unknown",
        "source": "model_guess",
        "read_at": None,
        "start_probability": None,
        "team_win_if_starts": None,
    }
    places: dict[str, dict[str, Any]] = {
        "note": {"missing": [note]},
        "name": {"goalies": {"home": [goalie], "away": []}},
        "feature": {"inputs": {"elo_logit": 0.0, "features": {f"f{text}": 1.0}}},
    }
    game = model_game(**places.get(position, {}))
    report = model_report(game)
    if position == "credit":
        report["credits"] = [f"c{text}"]
    if position == "limitation":
        report["limitations"] = [f"l{text}"]
    return report


_PLACES = ["note", "name", "feature", "credit", "limitation"]


@given(place=st.sampled_from(_PLACES), bad=_BAD)
def test_a_control_or_direction_character_is_refused_at_any_depth(place: str, bad: str) -> None:
    report = _upload_with_text(place, bad)
    with pytest.raises(HockeyModelError, match="control or text direction character"):
        check_upload(report, model_report_file(report))


@given(place=st.sampled_from(_PLACES), text=_NAMES)
def test_any_other_text_is_accepted(place: str, text: str) -> None:
    report = _upload_with_text(place, text)
    check_upload(report, model_report_file(report))


_UNIT = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)


def _win(home: float, low: float, high: float) -> dict[str, Any]:
    interval = {
        "home_low": low,
        "home_high": high,
        "away_low": 1.0 - high,
        "away_high": 1.0 - low,
    }
    return {"home": home, "away": 1.0 - home, "interval": interval}


@given(points=st.lists(_UNIT, min_size=3, max_size=3))
def test_an_interval_that_holds_its_value_is_accepted(points: list[float]) -> None:
    low, home, high = sorted(points)
    report = model_report(model_game(win=_win(home, low, high)))
    check_upload(report, model_report_file(report))


@given(home=st.floats(0.0, 0.5), gap=st.floats(1e-6, 0.4))
def test_an_interval_above_its_value_is_refused(home: float, gap: float) -> None:
    report = model_report(model_game(win=_win(home, home + gap, min(1.0, home + gap + 0.05))))
    with pytest.raises(HockeyModelError, match="the home interval"):
        check_upload(report, model_report_file(report))


@given(home=st.floats(0.5, 1.0), gap=st.floats(1e-6, 0.4))
def test_an_interval_below_its_value_is_refused(home: float, gap: float) -> None:
    report = model_report(model_game(win=_win(home, max(0.0, home - gap - 0.05), home - gap)))
    with pytest.raises(HockeyModelError, match="the home interval"):
        check_upload(report, model_report_file(report))
