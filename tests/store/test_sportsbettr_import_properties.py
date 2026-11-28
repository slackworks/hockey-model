"""Properties of the import of sportsbettr plays (#35): the time of a source, and the rerun."""

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sportsbettr_support import saved_plays

from hockey_model.sources.nhl_events import PBP_PARSER
from hockey_model.store.db import connect
from hockey_model.store.event_rebuild import rebuild_events
from hockey_model.store.source_reads import NHL_PBP
from hockey_model.store.sportsbettr_import import _skip_reason, import_games
from hockey_model.store.sportsbettr_source import LAST_SECOND, SourceGame, fetch_time

IMPORTED = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
FIRST_SECOND = 1_700_000_000
SLOW = settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
IDS = st.integers(1, 40).map(lambda n: f"20250207{n:02d}")
COUNTS = st.integers(1, 6)
# One game: the id, the fetch time in seconds, and how many plays of the saved game it holds.
GAMES = st.lists(
    st.tuples(IDS, st.integers(FIRST_SECOND, FIRST_SECOND + 10**7), COUNTS), max_size=6
)


def _games(drawn: list[tuple[str, int, int]]) -> list[SourceGame]:
    """Make source games from the draw. A second draw of one id is dropped."""
    seen: dict[str, SourceGame] = {}
    for game_id, stamp, count in drawn:
        plays = tuple(saved_plays(count))
        seen.setdefault(
            game_id, SourceGame(game_id, fetch_time(stamp), str(stamp), len(plays), plays)
        )
    return list(seen.values())


def _stored(conn) -> set[tuple]:
    return set(
        conn.execute(
            "SELECT key, fetched_at, sha256, status, parser FROM observations ORDER BY obs_id"
        )
    )


@given(
    value=st.one_of(
        st.integers(),
        st.booleans(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.text(max_size=12),
        st.none(),
        st.binary(max_size=8),
    )
)
def test_only_a_real_second_count_inside_the_range_is_a_time(value: object) -> None:
    moment = fetch_time(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value < LAST_SECOND:
        assert moment is not None
        assert moment.utcoffset() == timedelta(0)
        assert int(moment.timestamp()) == value
    else:
        assert moment is None


@given(
    game_id=st.one_of(IDS, st.text(max_size=12)),
    stamp=st.one_of(st.none(), st.integers(0, 2 * 10**9)),
    plays=st.integers(0, 3),
    count=st.one_of(st.none(), st.integers(0, 4)),
    fault=st.one_of(st.none(), st.just("a play is not JSON")),
)
def test_a_game_is_skipped_exactly_when_one_of_its_checks_fails(
    game_id: str, stamp: int | None, plays: int, count: int | None, fault: str | None
) -> None:
    when = None if stamp is None else fetch_time(stamp)
    game = SourceGame(
        game_id,
        when,
        None if stamp is None else str(stamp),
        count,
        tuple(saved_plays(plays)),
        fault,
    )
    reason = _skip_reason(game, IMPORTED)
    fine = (
        len(game_id) == 10
        and game_id.isascii()
        and game_id.isdigit()
        and fault is None
        and when is not None
        and when <= IMPORTED
        and plays > 0
        and count == plays
    )
    assert (reason is None) == fine


@SLOW
@given(drawn=GAMES)
def test_a_second_import_adds_nothing_and_the_order_does_not_change_what_is_stored(
    drawn: list[tuple[str, int, int]],
) -> None:
    games = _games(drawn)
    with tempfile.TemporaryDirectory() as tmp:
        first = connect(Path(tmp) / "first.db")
        second = connect(Path(tmp) / "second.db")
        report = import_games(first, games, IMPORTED)
        again = import_games(first, games, IMPORTED + timedelta(days=1))
        import_games(second, list(reversed(games)), IMPORTED)
        assert report.imported + report.already_imported + report.refused + report.skipped == len(
            games
        )
        assert (again.imported, again.refused, again.skipped) == (0, 0, 0)
        assert again.already_imported == report.imported
        assert _stored(first) == _stored(second)
        first.close()
        second.close()


@SLOW
@given(drawn=GAMES)
def test_a_rebuild_of_an_import_gives_the_rows_of_the_first_import(
    drawn: list[tuple[str, int, int]],
) -> None:
    games = _games(drawn)
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "store.db")
        import_games(conn, games, IMPORTED)
        query = "SELECT * FROM pbp_events ORDER BY obs_id, event_id"
        before = conn.execute(query).fetchall()
        rebuild_events(conn, NHL_PBP, PBP_PARSER)
        assert conn.execute(query).fetchall() == before
        conn.close()
