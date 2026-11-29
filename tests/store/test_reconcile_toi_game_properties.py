"""Property tests for the stored skater time on ice of check 3 (#35).

``_merged_seconds`` turns the intervals of a game into one total for each player. These tests
pin the rule over a generated input, so a lost or an invented second shows even when the
example in ``tests/test_reconcile_toi.py`` misses it.
"""

from hypothesis import given
from hypothesis import strategies as st

from hockey_model.stints import Interval
from hockey_model.store.reconcile_toi_game import _merged_seconds

HOME = "EDM"
AWAY = "LAK"

seconds = st.integers(min_value=0, max_value=4000)
players = st.integers(min_value=1, max_value=6)
interval_strategy = st.tuples(
    players, st.sampled_from([HOME, AWAY]), st.integers(1, 3), seconds, seconds
)


def _intervals(raw: list[tuple[int, str, int, int, int]]) -> list[Interval]:
    return [
        Interval(player, team, period, min(start, end), max(start, end))
        for player, team, period, start, end in raw
    ]


@given(st.lists(interval_strategy, max_size=12))
def test_a_split_interval_keeps_the_total_of_the_player(
    raw: list[tuple[int, str, int, int, int]],
) -> None:
    """Cutting one interval in two at any second inside it keeps the merged time equal."""
    whole = _intervals(raw)
    split: list[Interval] = []
    for interval in whole:
        cut = interval.start + (interval.end - interval.start) // 2
        head = Interval(interval.player_id, interval.team, interval.period, cut, interval.end)
        tail = Interval(interval.player_id, interval.team, interval.period, interval.start, cut)
        split.extend((head, tail))
    assert _merged_seconds(split) == _merged_seconds(whole)


def _union_seconds(raw: list[tuple[int, str, int, int, int]]) -> dict[int, int]:
    """Return the length of the union of the ranges of each player, computed by a sweep."""
    spans: dict[tuple[int, str, int], list[tuple[int, int]]] = {}
    for player, team, period, start, end in raw:
        low, high = min(start, end), max(start, end)
        if high > low:
            spans.setdefault((player, team, period), []).append((low, high))
    found: dict[int, int] = {}
    for (player, _, _), ranges in spans.items():
        total = 0
        low, high = sorted(ranges)[0]
        for start, end in sorted(ranges)[1:]:
            if start > high:
                total += high - low
                low, high = start, end
            else:
                high = max(high, end)
        found[player] = found.get(player, 0) + total + high - low
    return found


@given(st.lists(interval_strategy, max_size=12))
def test_the_total_of_a_player_is_the_length_of_the_union_of_its_ranges(
    raw: list[tuple[int, str, int, int, int]],
) -> None:
    """No second is counted twice, and no second of an interval is lost."""
    found = _merged_seconds(_intervals(raw))
    assert found == _union_seconds(raw)
