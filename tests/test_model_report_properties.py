"""Property tests of the model report."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from hockey_model.model_report import game_content_sha256, model_report_file, write_model_report
from hockey_model.report_fields import without_age
from hockey_model.store.timestamps import iso_utc

PROBABILITY = st.floats(min_value=0.0, max_value=1.0)
TEXT = st.text(alphabet="abcdef ", max_size=20)


@st.composite
def entries(draw: st.DrawFn) -> dict[str, Any]:
    """A game entry with each part that the hash reads."""
    goalie = {
        "nhl_id": draw(st.integers(1, 10**7)),
        "status": draw(st.sampled_from(["confirmed", "likely", "unknown"])),
        "read_at": draw(TEXT),
    }
    return {
        "game_id": draw(st.integers(1, 10**10)),
        "as_of": draw(TEXT),
        "win": {"home": draw(PROBABILITY)},
        "expected_goals": {"home": draw(st.floats(0.0, 20.0))},
        "inputs": {"elo_logit": draw(st.floats(-5.0, 5.0))},
        "training": {"fit_id": draw(st.integers(0, 100))},
        "goalies": {"home": [goalie], "away": []},
        "missing": [{"kind": "xg_form", "team": None, "note": draw(TEXT)}],
    }


def _reordered(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reordered(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reordered(item) for item in value]
    return value


CHANGES = {
    "game_id": lambda e: e.update(game_id=e["game_id"] + 1),
    "win": lambda e: e["win"].update(home=(e["win"]["home"] + 0.5) % 1.0),
    "expected_goals": lambda e: e["expected_goals"].update(home=e["expected_goals"]["home"] + 1),
    "inputs": lambda e: e["inputs"].update(elo_logit=e["inputs"]["elo_logit"] + 1),
    "training": lambda e: e["training"].update(fit_id=e["training"]["fit_id"] + 1),
    "goalie": lambda e: e["goalies"]["home"][0].update(
        nhl_id=e["goalies"]["home"][0]["nhl_id"] + 1
    ),
    "note": lambda e: e["missing"][0].update(note=e["missing"][0]["note"] + "x"),
    "kind": lambda e: e["missing"][0].update(kind="rest_unknown"),
}


@given(entry=entries(), name=st.sampled_from(sorted(CHANGES)))
def test_a_change_of_any_hashed_value_changes_the_hash(entry: dict[str, Any], name: str) -> None:
    changed = deepcopy(entry)
    CHANGES[name](changed)
    assert game_content_sha256(changed) != game_content_sha256(entry)


@given(entry=entries(), stamp=TEXT)
def test_the_hash_ignores_key_order_and_the_times_of_a_build(
    entry: dict[str, Any], stamp: str
) -> None:
    changed = _reordered(entry)
    changed["as_of"] = stamp
    changed["content_sha256"] = stamp
    changed["goalies"]["home"][0]["read_at"] = stamp
    assert game_content_sha256(changed) == game_content_sha256(entry)


LINES = st.lists(st.text(max_size=40), max_size=4)


@given(credits=LINES, limitations=LINES, gaps=LINES, level=st.floats(0.01, 0.99))
def test_a_written_report_reads_back_equal_and_with_the_same_bytes(
    credits: list[str], limitations: list[str], gaps: list[str], level: float
) -> None:
    model = {
        "version": "a" * 16,
        "fit_sha256": "b" * 64,
        "code_sha": None,
        "artifact_id": None,
        "features": [],
    }
    report = {
        "schema_version": 1,
        "date": "2026-01-20",
        "generated_at": "2026-01-20T12:00:00.000000+00:00",
        "level": level,
        "models": {"win": model},
        "credits": credits,
        "limitations": limitations,
        "training_gaps": gaps,
        "games": [],
    }
    with TemporaryDirectory() as first, TemporaryDirectory() as second:
        written = write_model_report(report, Path(first))
        again = write_model_report(report, Path(second))
        assert json.loads(written.read_text(encoding="utf-8")) == report
        assert written.read_bytes() == again.read_bytes()


@given(at=st.datetimes(min_value=datetime(2000, 1, 1), timezones=st.just(UTC)))
def test_the_file_name_holds_the_date_and_time_of_the_build(at: datetime) -> None:
    report = {"date": at.date().isoformat(), "generated_at": iso_utc(at)}
    name = model_report_file(report)
    assert name == f"model-report-{at:%Y-%m-%d}-{at:%H%M%S}Z.json"


NOTES = st.lists(
    st.fixed_dictionaries(
        {
            "kind": st.sampled_from(["stale_source", "xg_form"]),
            "note": st.tuples(TEXT, st.integers(0, 10**6), TEXT).map(
                lambda parts: f"{parts[0]}{parts[1]} hours old{parts[2]}"
            ),
        }
    ),
    max_size=5,
)


@given(notes=NOTES)
def test_the_age_removal_is_idempotent_and_touches_stale_notes_only(
    notes: list[dict[str, str]],
) -> None:
    once = without_age(notes)
    assert without_age(once) == once
    for before, after in zip(notes, once, strict=True):
        if before["kind"] == "stale_source":
            assert "hours old" not in after["note"]
        else:
            assert after == before
