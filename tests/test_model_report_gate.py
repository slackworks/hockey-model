"""Tests for the gate of the model report, which stays due until the last start (#453)."""

from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from seeding import utc

from hockey_model.report_gate import decide_model_report
from hockey_model.report_trigger import last_puck_drop

_CLOSES = utc("2026-11-05T08:00")


def test_the_last_puck_drop_is_the_latest_start() -> None:
    starts = [utc("2026-11-05T03:00"), utc("2026-11-04T23:00")]
    assert last_puck_drop(_CLOSES, starts) == utc("2026-11-05T03:00")


def test_a_day_with_no_games_has_its_last_puck_drop_at_the_close() -> None:
    assert last_puck_drop(_CLOSES, []) == _CLOSES


@given(st.lists(st.integers(0, 600), min_size=1, max_size=8))
def test_no_start_is_after_the_last_puck_drop(minutes: list[int]) -> None:
    starts = [utc("2026-11-04T17:00") + timedelta(minutes=m) for m in minutes]
    last = last_puck_drop(_CLOSES, starts)
    assert last in starts
    assert all(start <= last for start in starts)


@pytest.mark.parametrize(
    ("ahead", "games", "published", "expected"),
    [
        (True, 3, False, (True, True, "due")),
        (True, 3, True, (True, True, "replace")),
        # Every game started and the day has no release: the first report publishes late.
        (False, 3, False, (True, True, "late")),
        (False, 3, True, (False, False, "all-started")),
        (True, 0, False, (False, False, "no-games")),
        # Every game left a published day, and the release must say so.
        (True, 0, True, (True, True, "replace")),
        (False, 0, True, (False, False, "all-started")),
    ],
)
def test_the_model_report_decision(
    ahead: bool, games: int, published: bool, expected: tuple[bool, bool, str]
) -> None:
    found = decide_model_report(ahead=ahead, dry_run=False, games=games, published=published)
    assert (found.due, found.publish, found.reason) == expected
    assert not found.lookup_needed


@pytest.mark.parametrize(
    ("ahead", "published", "expected"),
    [
        # After the last puck drop no build runs, so an incomplete release needs its own run.
        (False, True, (True, True, "repair")),
        # Before it, the next build repairs the index, so the run is a replace.
        (True, True, (True, True, "replace")),
        (False, False, (True, True, "late")),
    ],
)
def test_a_release_with_a_broken_index_is_due_after_the_last_puck_drop(
    ahead: bool, published: bool, expected: tuple[bool, bool, str]
) -> None:
    found = decide_model_report(
        ahead=ahead, dry_run=False, games=3, published=published, complete=False
    )
    assert (found.due, found.publish, found.reason) == expected


def test_a_complete_release_is_the_default() -> None:
    found = decide_model_report(ahead=False, dry_run=False, games=3, published=True)
    assert found.reason == "all-started"


def test_the_decision_asks_for_the_release_state() -> None:
    found = decide_model_report(ahead=True, dry_run=False, games=3, published=None)
    assert found.lookup_needed
    assert not found.publish


@pytest.mark.parametrize("games", [0, 3])
def test_a_dry_run_builds_and_never_publishes(games: int) -> None:
    found = decide_model_report(ahead=False, dry_run=True, games=games, published=None)
    assert (found.due, found.publish, found.reason, found.lookup_needed) == (
        True,
        False,
        "dry-run",
        False,
    )
