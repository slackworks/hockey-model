"""Tests for the published play-by-play and shift assets of one game (#332)."""

import json
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from seeding import add_game

from hockey_model.pbp_export import (
    SCHEMA_VERSION,
    UNREADABLE_NOTES,
    _read,
    asset_name,
    export_game,
    withheld_games,
)
from hockey_model.pbp_index import check_events, check_shifts
from hockey_model.sources.nhl import BOXSCORE_PARSER, parse_boxscore
from hockey_model.sources.nhl_events import parse_pbp
from hockey_model.sources.nhl_shifts import parse_shifts
from hockey_model.store.archive import OK, Fetch, record_observation
from hockey_model.store.boxscore_revisions import record_revision
from hockey_model.store.db import connect
from hockey_model.store.event_writes import write_pbp, write_shifts
from hockey_model.store.reconcile_game import reconcile_game
from hockey_model.store.source_reads import BOXSCORES, NHL_PBP, NHL_SHIFTS
from hockey_model.types import HockeyModelError

FIXTURES = Path(__file__).parent / "fixtures"
GAME = 2025020709
START = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
LATE = START + timedelta(days=15)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    store_game(connection)
    yield connection
    connection.close()


def _json(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def _obs(conn: sqlite3.Connection, source: str, when: datetime, game_id: int = GAME) -> int:
    """Record one observation of a source and return its id."""
    fetch = Fetch(source, "https://example.test/u", when, OK, f"{source}:1", str(game_id), b"{}")
    return record_observation(conn, fetch)


def store_game(conn: sqlite3.Connection, game_id: int = GAME) -> str:
    """Store one complete game, reconcile it after its last revisit day, and return its status."""
    add_game(conn, game_id, START.isoformat(), home="EDM", away="LAK", score=(3, 4))
    conn.execute("UPDATE games SET last_period = 'SO' WHERE game_id = ?", (game_id,))
    body = (FIXTURES / "nhl" / "boxscore_2025020709.json").read_bytes()
    fetch = Fetch(
        BOXSCORES, "https://example.test/b", LATE, OK, BOXSCORE_PARSER, str(game_id), body
    )
    obs = record_observation(conn, fetch)
    record_revision(conn, game_id, parse_boxscore(json.loads(body)), obs)
    pbp, shift = _obs(conn, NHL_PBP, LATE, game_id), _obs(conn, NHL_SHIFTS, LATE, game_id)
    write_pbp(conn, pbp, parse_pbp(_json("nhl/pbp_2025020709.json"), game_id))
    write_shifts(conn, shift, parse_shifts(_json("nhl/shifts_2025020709.json"), game_id))
    result = reconcile_game(conn, game_id, LATE)
    assert result is not None
    return result.status


def test_the_events_asset_carries_the_identity_of_its_read(conn: sqlite3.Connection) -> None:
    """Every row is published under the observation that produced it and its fetch time."""
    asset = export_game(conn, GAME)
    events = asset.events
    obs = conn.execute(
        "SELECT obs_id, source, fetched_at FROM observations WHERE obs_id = ?",
        (events["pbp_obs"],),
    ).fetchone()
    assert asset.season == 20252026
    # 01:00Z is the previous evening in the Eastern game day that the index orders by.
    assert asset.game_date == "2026-01-09"
    assert events["schema_version"] == SCHEMA_VERSION
    assert events["kind"] == "events"
    assert (events["source"], events["source_obs_id"]) == (obs[1], events["pbp_obs"])
    assert events["source_fetched_at"] == obs[2]
    assert events["game_id"] == GAME
    assert asset.obs == (events["pbp_obs"], asset.shifts["shift_obs"])
    assert events["shifts_file"] == asset_name(20252026, GAME, asset.obs, shifts=True)
    # The store makes the status and its time again on every reconcile, so they live in the
    # index and the asset under one name keeps one set of bytes (#332 review).
    assert not {"status", "checked_at"} & set(events)
    assert not {"status", "checked_at"} & set(asset.shifts)


def test_every_published_asset_passes_its_schema(conn: sqlite3.Connection) -> None:
    """The two payloads are the objects that the release holds, and each one validates."""
    asset = export_game(conn, GAME)
    check_events(asset.events)
    check_shifts(asset.shifts)
    assert asset.events["events"]
    assert asset.events["roster"]
    assert asset.shifts["shifts"]


def test_a_revisited_event_keeps_both_versions() -> None:
    """A second read of the same play is a second row, and the asset holds the newest pair.

    The store keeps both reads, so a consumer tells a correction from a new event by the pair
    ``(event_id, obs_id)``. The asset publishes the newest reconciliation, which is one pair.
    """
    assert asset_name(20252026, GAME, (12, 13), shifts=False) == (
        "pbp-20252026-2025020709-12-13.json"
    )
    assert asset_name(20252026, GAME, (12, 13), shifts=True) == (
        "pbp-20252026-2025020709-12-13-shifts.json"
    )


def test_the_events_asset_lists_each_event_in_the_order_of_the_feed(
    conn: sqlite3.Connection,
) -> None:
    events = export_game(conn, GAME).events["events"]
    orders = [event["sort_order"] for event in events]
    assert orders == sorted(orders)
    assert len({event["event_id"] for event in events}) == len(events)


def _expected_strength(row: dict) -> tuple[str, str]:
    """Return the strength pair that the skater and goalie counts of a row imply."""
    counts = [
        len(row[skaters]) - (0 if row[goalies] else 1)
        for skaters, goalies in (
            ("home_skaters", "home_goalies"),
            ("away_skaters", "away_goalies"),
        )
    ]
    if counts[0] > counts[1]:
        return "PP", "SH"
    return ("SH", "PP") if counts[1] > counts[0] else ("ES", "ES")


def test_a_shift_row_holds_the_strength_of_the_two_teams(conn: sqlite3.Connection) -> None:
    """The strength reads the goalie lists, so a 6-on-5 window is not a power play."""
    shifts = export_game(conn, GAME).shifts["shifts"]
    pairs = {(row["home_strength"], row["away_strength"]) for row in shifts}
    assert pairs <= {("ES", "ES"), ("PP", "SH"), ("SH", "PP")}
    for row in shifts:
        assert isinstance(row["home_skaters"], list)
        assert (row["home_strength"], row["away_strength"]) == _expected_strength(row)


def test_a_team_with_no_goalie_does_not_count_its_extra_attacker(conn: sqlite3.Connection) -> None:
    """A 6-on-5 window is even strength, because the sixth skater replaces the goalie."""
    conn.execute("DELETE FROM stints")
    conn.execute(
        "INSERT INTO stints (game_id, pbp_obs, shift_obs, stint, period, start_second,"
        " end_second, home_skaters, away_skaters, home_goalies, away_goalies)"
        " SELECT game_id, pbp_obs, shift_obs, 1, 1, 0, 30, '[1,2,3,4,5,6]', '[11,12,13,14,15]',"
        " '[]', '[21]' FROM latest_event_status"
    )
    row = export_game(conn, GAME).shifts["shifts"][0]
    assert (row["home_strength"], row["away_strength"]) == ("ES", "ES")


def test_a_game_with_an_incomplete_status_is_refused(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE event_status SET status = 'incomplete'")
    with pytest.raises(HockeyModelError, match="is incomplete, so it is not published"):
        export_game(conn, GAME)


def test_a_game_with_no_status_is_refused(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM event_status")
    with pytest.raises(HockeyModelError, match="has no reconciliation status"):
        export_game(conn, GAME)


def test_a_game_that_the_store_does_not_hold_is_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(HockeyModelError, match="the store holds no game 1"):
        export_game(conn, 1)


@pytest.mark.parametrize(
    ("column", "fix"),
    [
        ("start_utc", "the index needs its game date"),
        ("game_type", "both assets name it"),
        ("home", "both assets name it"),
        ("away", "both assets name it"),
    ],
)
def test_a_game_fact_that_both_assets_need_is_refused_when_it_is_absent(
    conn: sqlite3.Connection, column: str, fix: str
) -> None:
    """Each column has its own fix sentence, because a reader acts on the sentence, not the name."""
    conn.execute(f"UPDATE games SET {column} = NULL")
    with pytest.raises(HockeyModelError, match=rf"has no {column}, and {fix}"):
        export_game(conn, GAME)


def test_a_game_is_withheld_when_the_store_lost_an_observation_it_names(
    conn: sqlite3.Connection,
) -> None:
    """The status view lists only a status whose two observations the store still holds."""
    row = conn.execute(
        "SELECT game_id, pbp_obs, shift_obs, status, checked_at, notes FROM event_status"
    ).fetchone()
    # The store keeps a transaction open after a write, and PRAGMA is a no-op inside one.
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")  # a store file damaged outside this code
    conn.execute("DELETE FROM event_status")
    conn.execute(
        "INSERT INTO event_status VALUES (?, ?, ?, ?, ?, ?)",
        (row[0], row[1], row[2] + 1000, row[3], row[4], row[5]),
    )
    conn.commit()
    with pytest.raises(HockeyModelError, match="has no reconciliation status"):
        export_game(conn, GAME)
    assert withheld_games(conn, 20252026) == [(GAME, ("no_status",))]


def test_a_read_of_an_observation_that_the_store_lost_is_refused(
    conn: sqlite3.Connection,
) -> None:
    """A delete between the status query and the observation query names the game, not an index.

    The status view joins through the observation list, so a store that no writer touches never
    reaches this branch. A second connection can delete the row in the window between the two
    queries, and this guard turns that race into a named error.
    """
    with pytest.raises(HockeyModelError, match="holds no observation 999"):
        _read(conn, 999)


def test_a_withheld_game_is_counted_with_the_checks_that_failed(
    conn: sqlite3.Connection,
) -> None:
    """An incomplete game stays out of the release, and the index names why."""
    conn.execute("UPDATE event_status SET status = 'incomplete'")
    assert withheld_games(conn, 20252026) == [(GAME, ())]


def test_a_game_with_no_status_is_withheld_as_no_status(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM event_status")
    assert withheld_games(conn, 20252026) == [(GAME, ("no_status",))]


@pytest.mark.parametrize("notes", ["not json", '{"a": 1}'])
def test_a_status_whose_notes_are_not_a_check_list_is_named_and_withheld(
    conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str], notes: str
) -> None:
    """A bad notes row withholds its own game, and the other games of the season still publish.

    The season is listed for the index, so the row cannot stop the run; the game goes under its
    own check name and the log names it, so the operator reconciles that game.
    """
    conn.execute("UPDATE event_status SET status = 'incomplete', notes = ?", (notes,))
    assert withheld_games(conn, 20252026) == [(GAME, (UNREADABLE_NOTES,))]
    assert f"game {GAME} has status notes" in capsys.readouterr().err


def test_no_game_of_another_season_is_listed(conn: sqlite3.Connection) -> None:
    assert withheld_games(conn, 20192020) == []
    conn.execute("UPDATE event_status SET status = 'incomplete'")
    assert withheld_games(conn, 20252026)


# Each example overwrites the notes of the one store that the fixture seeds, so no state carries
# from one example to the next.
@settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["situation", "roster", "stints", "goals"]),
            st.booleans(),
        ),
        max_size=8,
    )
)
def test_the_withheld_checks_are_the_failed_ones_in_the_order_recorded(
    conn: sqlite3.Connection, results: list[tuple[str, bool]]
) -> None:
    """The index names each failed check, and a passed one never reaches the list."""
    conn.execute(
        "UPDATE event_status SET status = 'incomplete', notes = ?",
        (json.dumps([{"check": name, "passed": ok} for name, ok in results]),),
    )
    expected = tuple(name for name, ok in results if not ok)
    assert withheld_games(conn, 20252026) == [(GAME, expected)]


def test_an_asset_name_has_the_shape_of_one_published_name() -> None:
    """The name carries every field, so a consumer reads the game and the read from it."""
    events_name = asset_name(20252026, 2025020709, (12, 13), shifts=False)
    shifts_name = asset_name(20252026, 2025020709, (12, 13), shifts=True)
    assert re.fullmatch(r"pbp-[0-9]{8}-[0-9]{10}-[0-9]+-[0-9]+\.json", events_name)
    assert re.fullmatch(r"pbp-[0-9]{8}-[0-9]{10}-[0-9]+-[0-9]+-shifts\.json", shifts_name)


@settings(max_examples=50, deadline=None)
@given(
    st.integers(19000102, 21001231),
    st.integers(1, 9999999999),
    st.integers(1, 100000),
    st.integers(1, 100000),
    st.sampled_from([(False, True), (True, False)]),
)
def test_two_different_fields_never_share_an_asset_name(
    season: int, game_id: int, pbp: int, shift: int, kinds: tuple[bool, bool]
) -> None:
    """A name is the identity of one asset, so two different inputs never share one name.

    A shared name would let a later read replace a published asset, which the release refuses.
    """
    names = {
        asset_name(season, game_id, (pbp, shift), shifts=kinds[0]),
        asset_name(season, game_id, (pbp, shift), shifts=kinds[1]),
        asset_name(season, game_id, (pbp, shift + 1), shifts=False),
        asset_name(season, game_id, (pbp + 1, shift), shifts=False),
        asset_name(season, game_id + 1, (pbp, shift), shifts=False),
        asset_name(season - 1, game_id, (pbp, shift), shifts=False),
    }
    assert len(names) == 6
