"""Tests for the reconciliation of one stored game (#35)."""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from seeding import add_game

from hockey_model.reconcile_toi import (
    STRENGTH_TOI_TOLERANCE_S,
    StintStrength,
    merged_shift_counts,
    stint_strengths,
)
from hockey_model.sources.espn_summary import EspnSkaterToi, EspnSummary, parse_summary
from hockey_model.sources.nhl import BOXSCORE_PARSER, parse_boxscore
from hockey_model.sources.nhl_events import parse_pbp
from hockey_model.sources.nhl_shifts import parse_shifts
from hockey_model.stints import GOALIE
from hockey_model.store import reconcile_game as reconcile_module
from hockey_model.store.archive import HTTP_ERROR, OK, SHAPE_ERROR, Fetch, record_observation
from hockey_model.store.boxscore_revisions import record_revision
from hockey_model.store.db import StoreError, connect
from hockey_model.store.event_writes import write_espn, write_pbp, write_shifts
from hockey_model.store.reconcile_game import reconcile_game, reconcile_games
from hockey_model.store.source_reads import BOXSCORES, ESPN_SUMMARY, NHL_PBP, NHL_SHIFTS
from hockey_model.store.stint_build import build_game_stints, game_inputs

FIXTURES = Path(__file__).parent.parent / "fixtures"
GAME = 2025020709
START = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
EARLY = START + timedelta(days=1)
LATE = START + timedelta(days=15)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "store.db")
    add_game(connection, GAME, START.isoformat(), home="EDM", away="LAK", score=(3, 4))
    connection.execute("UPDATE games SET last_period = 'SO'")
    yield connection
    connection.close()


def _json(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def _obs(conn: sqlite3.Connection, source: str, when: datetime) -> int:
    return record_observation(
        conn, Fetch(source, "https://example.test/u", when, OK, f"{source}:1", str(GAME), b"{}")
    )


def _store(conn: sqlite3.Connection, when: datetime, *, events=None) -> tuple[int, int]:
    pbp, shift = _obs(conn, NHL_PBP, when), _obs(conn, NHL_SHIFTS, when)
    rows = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME)
    write_pbp(conn, pbp, rows if events is None else replace(rows, events=events))
    write_shifts(conn, shift, parse_shifts(_json("nhl/shifts_2025020709.json"), GAME))
    return pbp, shift


def _boxscore(conn: sqlite3.Connection, when: datetime = LATE) -> None:
    body = (FIXTURES / "nhl" / "boxscore_2025020709.json").read_bytes()
    fetch = Fetch(BOXSCORES, "https://example.test/b", when, OK, BOXSCORE_PARSER, str(GAME), body)
    obs = record_observation(conn, fetch)
    record_revision(conn, GAME, parse_boxscore(json.loads(body)), obs)


def _status(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute("SELECT * FROM event_status ORDER BY pbp_obs, shift_obs").fetchall()


def _checks(conn: sqlite3.Connection) -> dict[str, bool]:
    notes = json.loads(conn.execute("SELECT notes FROM latest_event_status").fetchone()[0])
    return {n["check"]: n["passed"] for n in notes}


def test_a_complete_game_after_the_last_revisit_is_reconciled(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    pbp, shift = _store(conn, LATE)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "reconciled"
    row = _status(conn)[0]
    assert row[:4] == (GAME, pbp, shift, "reconciled")
    assert row[4] == "2026-01-25T01:00:00.000000+00:00"
    assert _checks(conn) == {
        "goals_by_team": True,
        "goals_by_player": True,
        "roster": True,
        "situation": True,
        "game_state": True,
        "espn_teams": True,
        "shift_lengths": True,
        "shift_toi": True,
        "strength_toi": True,
    }


def test_a_game_read_before_the_last_revisit_is_provisional(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store(conn, EARLY)
    result = reconcile_game(conn, GAME, EARLY)
    assert result is not None
    assert result.status == "provisional"
    assert all(_checks(conn).values())


def test_a_summary_read_before_the_last_revisit_keeps_a_late_game_provisional(
    conn: sqlite3.Connection,
) -> None:
    """The summary is an input, so a read of it on the game night does not settle the game."""
    _boxscore(conn)
    _store(conn, LATE)
    _espn(conn, parse_summary(_json("espn/summary_401803060.json"), "401803060"), when=EARLY)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "provisional"


def test_the_newest_summary_read_sets_the_revisit_rule(conn: sqlite3.Connection) -> None:
    """An older summary read cannot settle a game whose newest read is late."""
    _boxscore(conn)
    _store(conn, LATE)
    _espn(conn, parse_summary(_json("espn/summary_401803060.json"), "401803060"), when=EARLY)
    _failed_espn(conn, LATE)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["espn_teams"] is False


def test_a_summary_read_with_no_row_never_holds_a_game_provisional(
    conn: sqlite3.Connection,
) -> None:
    """A failed summary read fails its check. Its own time must not keep the game unsettled."""
    _boxscore(conn)
    _store(conn, LATE)
    _failed_espn(conn, EARLY)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["espn_teams"] is False


def test_a_game_with_no_start_time_is_a_store_error_that_names_the_fix(
    conn: sqlite3.Connection,
) -> None:
    """A NULL start cannot settle a game. It is a corrupt row, not a provisional game."""
    _boxscore(conn)
    _store(conn, LATE)
    conn.execute("UPDATE games SET start_utc = NULL")
    with pytest.raises(StoreError, match=rf"game {GAME}: the game has no start time"):
        reconcile_game(conn, GAME, LATE)


def test_a_missing_goal_makes_a_settled_game_incomplete_and_names_the_checks(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    events = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME).events
    first_goal = next(i for i, e in enumerate(events) if e.type == "goal")
    _store(conn, LATE, events=events[:first_goal] + events[first_goal + 1 :])
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    checks = _checks(conn)
    assert checks["goals_by_team"] is False
    assert checks["goals_by_player"] is False


def test_a_missing_goal_leaves_the_game_provisional_before_the_last_revisit(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    events = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME).events
    first_goal = next(i for i, e in enumerate(events) if e.type == "goal")
    _store(conn, EARLY, events=events[:first_goal] + events[first_goal + 1 :])
    result = reconcile_game(conn, GAME, EARLY)
    assert result is not None
    assert result.status == "provisional"
    assert _checks(conn)["goals_by_team"] is False


def test_a_game_with_no_boxscore_fails_the_player_check_with_a_reason(
    conn: sqlite3.Connection,
) -> None:
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    notes = json.loads(conn.execute("SELECT notes FROM event_status").fetchone()[0])
    entry = next(n for n in notes if n["check"] == "goals_by_player")
    assert entry == {
        "check": "goals_by_player",
        "passed": False,
        "detail": {"reason": "the game has no boxscore"},
    }


def test_a_game_with_no_final_score_fails_the_team_check(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE games SET state = 'LIVE', home_score = NULL, away_score = NULL")
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    assert _checks(conn)["goals_by_team"] is False


def _espn(conn: sqlite3.Connection, summary: EspnSummary, when: datetime = LATE) -> None:
    obs = record_observation(
        conn, Fetch(ESPN_SUMMARY, "https://example.test/e", when, OK, "espn_summary:1", str(GAME))
    )
    write_espn(conn, obs, GAME, summary)


def test_an_espn_summary_of_the_two_teams_passes_the_team_check(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    _espn(conn, parse_summary(_json("espn/summary_401803060.json"), "401803060"))
    reconcile_game(conn, GAME, LATE)
    assert _checks(conn)["espn_teams"] is True


def test_an_espn_summary_of_another_team_fails_the_team_check(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    summary = parse_summary(_json("espn/summary_401803060.json"), "401803060")
    skaters = tuple(replace(s, team="CGY") if s.team == "LAK" else s for s in summary.skaters)
    _espn(conn, EspnSummary(skaters))
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["espn_teams"] is False


def test_a_game_with_no_espn_summary_notes_that_the_team_check_was_skipped(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    notes = json.loads(conn.execute("SELECT notes FROM event_status").fetchone()[0])
    entry = next(n for n in notes if n["check"] == "espn_teams")
    assert entry == {
        "check": "espn_teams",
        "passed": True,
        "detail": {
            "skipped": "no ESPN summary is stored for the game, because no ESPN event matched "
            "it or the summary is not read yet"
        },
    }


def test_a_refused_newest_espn_summary_fails_the_team_check(conn: sqlite3.Connection) -> None:
    """An older summary of the wrong team must not be forgotten when a newer one is refused."""
    _boxscore(conn)
    _store(conn, LATE)
    summary = parse_summary(_json("espn/summary_401803060.json"), "401803060")
    wrong = EspnSummary(
        tuple(replace(s, team="CGY") if s.team == "LAK" else s for s in summary.skaters)
    )
    _espn(conn, wrong)
    when = LATE + timedelta(hours=1)
    refused = Fetch(
        ESPN_SUMMARY,
        "u",
        when,
        SHAPE_ERROR,
        "espn_summary:1",
        str(GAME),
        b"{}",
        error="the summary names no skater",
    )
    record_observation(conn, refused)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    notes = json.loads(conn.execute("SELECT notes FROM event_status").fetchone()[0])
    entry = next(n for n in notes if n["check"] == "espn_teams")
    assert entry["passed"] is False
    assert entry["detail"] == {
        "reason": "the newest ESPN summary was refused (the summary names no skater)"
    }


def test_a_refusal_with_no_recorded_cause_says_so(conn: sqlite3.Connection) -> None:
    """A refusal that names no fault is not silent about the gap."""
    home, _ = _named_game(conn)
    _espn(conn, EspnSummary((_espn_row("EDM", 1, "Connor McDavid", _stint_totals(conn)[home]),)))
    when = LATE + timedelta(hours=1)
    record_observation(
        conn, Fetch(ESPN_SUMMARY, "u", when, SHAPE_ERROR, "espn_summary:1", str(GAME), b"{}")
    )
    reconcile_game(conn, GAME, LATE)
    note = _note(conn, "espn_teams")
    assert note["passed"] is False
    assert note["detail"] == {"reason": "the newest ESPN summary was refused (no reason recorded)"}


def test_a_failed_newest_espn_read_does_not_fall_back_to_an_older_summary(
    conn: sqlite3.Connection,
) -> None:
    """A read that failed is the newest read of the game, and the team check reports it."""
    home, _ = _named_game(conn)
    mine = _stint_totals(conn)[home]
    _espn(conn, EspnSummary((_espn_row("EDM", 1, "Connor McDavid", mine),)))
    _failed_espn(conn, LATE + timedelta(days=1))
    reconcile_game(conn, GAME, LATE + timedelta(days=1))
    note = _note(conn, "espn_teams")
    assert note["passed"] is False
    assert note["detail"] == {
        "reason": "the newest ESPN summary read did not give rows: status http_error "
        "(503 from the source)"
    }


def test_a_second_run_replaces_the_row_of_the_same_pair(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    reconcile_game(conn, GAME, LATE + timedelta(hours=1))
    rows = _status(conn)
    assert len(rows) == 1
    assert rows[0][4] == "2026-01-25T02:00:00.000000+00:00"


def test_a_game_with_no_shift_rows_gives_no_status(conn: sqlite3.Connection) -> None:
    pbp = _obs(conn, NHL_PBP, LATE)
    write_pbp(conn, pbp, parse_pbp(_json("nhl/pbp_2025020709.json"), GAME))
    assert reconcile_game(conn, GAME, LATE) is None
    assert _status(conn) == []


def test_a_check_that_raises_leaves_the_stints_and_the_status_as_they_were(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _boxscore(conn)
    _store(conn, LATE)

    def boom(*args: object) -> list[object]:
        raise StoreError("game 1: a check failed")

    monkeypatch.setattr(reconcile_module, "_checks", boom)
    with pytest.raises(StoreError, match="a check failed"):
        reconcile_game(conn, GAME, LATE)
    assert conn.execute("SELECT COUNT(*) FROM stints").fetchone() == (0,)
    assert _status(conn) == []


def test_a_game_with_one_early_and_one_late_read_is_provisional(conn: sqlite3.Connection) -> None:
    """The newer of the two reads does not settle a game. The older one decides."""
    _boxscore(conn)
    pbp, shift = _obs(conn, NHL_PBP, LATE), _obs(conn, NHL_SHIFTS, EARLY)
    write_pbp(conn, pbp, parse_pbp(_json("nhl/pbp_2025020709.json"), GAME))
    write_shifts(conn, shift, parse_shifts(_json("nhl/shifts_2025020709.json"), GAME))
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "provisional"


@pytest.mark.parametrize("column", ["start_utc", "fetched_at"])
def test_a_stored_time_that_does_not_parse_is_a_store_error_that_names_the_game(
    conn: sqlite3.Connection, column: str
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    if column == "start_utc":
        conn.execute("UPDATE games SET start_utc = 'garbage'")
    else:
        conn.execute("UPDATE observations SET fetched_at = 'garbage' WHERE source = ?", (NHL_PBP,))
    with pytest.raises(StoreError, match=rf"game {GAME}: .*garbage"):
        reconcile_game(conn, GAME, LATE)


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("completeness", "incomplete", "the newest boxscore revision is incomplete"),
        ("identity", "mismatched", "the newest boxscore revision names another game or teams"),
    ],
)
def test_a_boxscore_revision_that_is_not_sound_fails_the_player_check_with_a_reason(
    conn: sqlite3.Connection, column: str, value: str, reason: str
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    conn.execute(f"UPDATE boxscore_revisions SET {column} = ?", (value,))
    reconcile_game(conn, GAME, LATE)
    notes = json.loads(conn.execute("SELECT notes FROM event_status").fetchone()[0])
    entry = next(n for n in notes if n["check"] == "goals_by_player")
    assert entry["passed"] is False
    assert entry["detail"] == {"reason": reason}


def test_a_boxscore_revision_with_no_goal_count_fails_the_player_check_with_a_reason(
    conn: sqlite3.Connection,
) -> None:
    """The goals column is nullable, so a read that gives no count must not abort the run."""
    _boxscore(conn)
    _store(conn, LATE)
    conn.execute("UPDATE skater_game_revisions SET goals = NULL")
    reconcile_game(conn, GAME, LATE)
    note = _note(conn, "goals_by_player")
    assert note["passed"] is False
    assert note["detail"]["reason"] == "the newest boxscore revision gives no goal count"
    assert note["detail"]["players"] == [
        nhl_id
        for (nhl_id,) in conn.execute(
            "SELECT nhl_id FROM skater_game_revisions ORDER BY nhl_id"
        ).fetchall()
    ]


def test_an_unverified_boxscore_revision_is_read_and_the_check_can_pass(
    conn: sqlite3.Connection,
) -> None:
    """A revision from before the identity check is read, and the player goals still decide."""
    _boxscore(conn)
    _store(conn, LATE)
    conn.execute("UPDATE boxscore_revisions SET identity = 'unverified'")
    reconcile_game(conn, GAME, LATE)
    assert _checks(conn)["goals_by_player"] is True


def test_a_shift_that_ends_before_it_starts_makes_a_settled_game_incomplete(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    pbp, shift = _obs(conn, NHL_PBP, LATE), _obs(conn, NHL_SHIFTS, LATE)
    write_pbp(conn, pbp, parse_pbp(_json("nhl/pbp_2025020709.json"), GAME))
    rows = parse_shifts(_json("nhl/shifts_2025020709.json"), GAME)
    inverted = replace(rows.shifts[0], start_second=500, end_second=400)
    write_shifts(conn, shift, replace(rows, shifts=(*rows.shifts, inverted)))
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["shift_lengths"] is False


def test_a_goal_with_no_owner_team_fails_the_team_check(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    events = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME).events
    first = next(i for i, e in enumerate(events) if e.type == "goal")
    nameless = replace(events[first], owner_team=None)
    _store(conn, LATE, events=(*events[:first], nameless, *events[first + 1 :]))
    reconcile_game(conn, GAME, LATE)
    assert _checks(conn)["goals_by_team"] is False
    notes = json.loads(conn.execute("SELECT notes FROM event_status").fetchone()[0])
    entry = next(n for n in notes if n["check"] == "goals_by_team")
    assert entry["detail"]["found"]["null"] == 1


def test_a_play_by_play_that_is_still_live_fails_the_game_state_check(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    pbp, _ = _store(conn, LATE)
    conn.execute("UPDATE pbp_events SET game_state = 'LIVE' WHERE obs_id = ?", (pbp,))
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["game_state"] is False


def _store_recoded(conn: sqlite3.Connection, event_id: int, kind: str) -> None:
    """Store the game with code 0440 on one event. It needs more away skaters than are on ice."""
    events = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME).events
    recoded = tuple(
        replace(e, type=kind, situation_code="0440") if e.event_id == event_id else e
        for e in events
    )
    _store(conn, LATE, events=recoded)


@pytest.mark.parametrize("kind", ["period-end", "game-end"])
def test_the_code_of_an_end_event_does_not_reach_the_situation_check(
    conn: sqlite3.Connection, kind: str
) -> None:
    _boxscore(conn)
    _store_recoded(conn, 418, kind)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "reconciled"
    assert _checks(conn)["situation"] is True


def test_the_same_code_on_a_stoppage_fails_the_situation_check(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store_recoded(conn, 417, "stoppage")
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    assert _checks(conn)["situation"] is False


def test_a_game_end_code_for_the_strength_after_the_winning_goal_is_not_read(
    conn: sqlite3.Connection,
) -> None:
    """A power play goal ends overtime, and only the game-end code gives 3-on-3 (#511)."""
    _boxscore(conn)
    events = parse_pbp(_json("nhl/pbp_2025020709.json"), GAME).events
    last = next(e for e in events if e.event_id == 418)
    assert last.situation_code == "1341"
    end = replace(
        last, event_id=9999, sort_order=last.sort_order + 1, type="game-end", situation_code="0440"
    )
    _store(conn, LATE, events=(*events, end))
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "reconciled"
    assert _checks(conn)["situation"] is True


def _served(conn: sqlite3.Connection) -> tuple[int, int]:
    stints = conn.execute("SELECT COUNT(*) FROM latest_stints").fetchone()[0]
    return stints, conn.execute("SELECT COUNT(*) FROM latest_event_status").fetchone()[0]


def test_a_rerun_that_fails_removes_the_old_status_and_stints_of_the_game(
    conn: sqlite3.Connection,
) -> None:
    """The probe of the review: the first run is reconciled, and the inputs stop parsing."""
    _boxscore(conn)
    _store(conn, LATE)
    first = reconcile_game(conn, GAME, LATE)
    assert first is not None
    assert first.status == "reconciled"
    assert _served(conn)[1] == 1
    conn.execute("UPDATE games SET start_utc = 'garbage'")
    with pytest.raises(StoreError, match="garbage"):
        reconcile_game(conn, GAME, LATE)
    assert _served(conn) == (0, 0)
    assert _status(conn) == []


def test_a_rerun_that_fails_in_the_builder_removes_the_old_status_too(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    conn.execute("UPDATE shifts SET team = 'CGY' WHERE rowid = (SELECT MIN(rowid) FROM shifts)")
    with pytest.raises(StoreError, match="neither the home team"):
        reconcile_game(conn, GAME, LATE)
    assert _served(conn) == (0, 0)


def test_a_failed_game_loses_its_status_and_another_game_keeps_its_own(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    conn.execute("UPDATE games SET start_utc = 'garbage'")
    report = reconcile_games(conn, LATE)
    assert report.failed
    assert _served(conn) == (0, 0)


def test_a_shift_chart_with_no_goalie_shift_cannot_reach_reconciled(
    conn: sqlite3.Connection,
) -> None:
    """The probe of the review: every goalie shift is deleted, and the nets read as empty."""
    _boxscore(conn)
    _store(conn, LATE)
    goalies = "SELECT player_id FROM pbp_roster WHERE position = 'G'"
    conn.execute(f"DELETE FROM shifts WHERE player_id IN ({goalies})")
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "incomplete"
    checks = _checks(conn)
    assert checks["situation"] is False
    assert checks["roster"] is True
    assert checks["shift_lengths"] is True


def test_a_boxscore_read_before_the_last_revisit_keeps_the_game_provisional(
    conn: sqlite3.Connection,
) -> None:
    """The play-by-play and the shifts are late, and the boxscore is the early one."""
    _boxscore(conn, EARLY)
    _store(conn, LATE)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "provisional"


def test_a_boxscore_read_after_the_last_revisit_settles_the_game(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn, LATE + timedelta(days=1))
    _store(conn, LATE)
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert result.status == "reconciled"


def test_a_run_for_a_newer_pair_removes_the_rows_of_the_older_pair(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    newest = _store(conn, LATE + timedelta(days=1))
    reconcile_game(conn, GAME, LATE + timedelta(days=1))
    pairs = {(row[0], row[1]) for row in conn.execute("SELECT pbp_obs, shift_obs FROM stints")}
    assert pairs == {newest}
    assert [(row[1], row[2]) for row in _status(conn)] == [newest]


def test_a_run_for_one_game_leaves_the_rows_of_another_game(conn: sqlite3.Connection) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    conn.execute(
        "INSERT INTO event_status (game_id, pbp_obs, shift_obs, status, checked_at, notes)"
        " VALUES (?, 1, 2, 'reconciled', 'x', '[]')",
        (GAME + 1,),
    )
    reconcile_game(conn, GAME, LATE)
    assert conn.execute(
        "SELECT COUNT(*) FROM event_status WHERE game_id = ?", (GAME + 1,)
    ).fetchone() == (1,)


def test_a_boxscore_revision_with_a_bad_time_fails_only_its_game(
    conn: sqlite3.Connection,
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    assert reconcile_game(conn, GAME, LATE) is not None
    conn.execute("UPDATE boxscore_revisions SET fetched_at = 'garbage'")
    report = reconcile_games(conn, LATE, [GAME])
    assert len(report.failed) == 1
    assert f"game {GAME}" in report.failed[0]
    assert "garbage" in report.failed[0]
    assert _status(conn) == []


@pytest.mark.parametrize(
    ("source", "parser"), [(NHL_PBP, "nhl_pbp:1"), (NHL_SHIFTS, "nhl_shifts:1")]
)
def test_a_newer_refused_pair_removes_the_rows_of_the_older_pair(
    conn: sqlite3.Connection, source: str, parser: str
) -> None:
    _boxscore(conn)
    _store(conn, LATE)
    assert reconcile_game(conn, GAME, LATE) is not None
    later = LATE + timedelta(days=1)
    record_observation(conn, Fetch(source, "u", later, SHAPE_ERROR, parser, str(GAME), b"{}"))
    assert reconcile_game(conn, GAME, later) is None
    assert _status(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM stints").fetchone() == (0,)


def _note(conn: sqlite3.Connection, check: str) -> dict[str, Any]:
    notes = json.loads(conn.execute("SELECT notes FROM latest_event_status").fetchone()[0])
    return next(n for n in notes if n["check"] == check)


def _skater_of(conn: sqlite3.Connection, team: str) -> int:
    """Return one skater of ``team`` that the shift chart names."""
    found = conn.execute(
        "SELECT DISTINCT s.player_id FROM shifts s JOIN pbp_roster r"
        " ON r.game_id = s.game_id AND r.player_id = s.player_id"
        " WHERE s.team = ? AND r.position != 'G' ORDER BY s.player_id LIMIT 1",
        (team,),
    ).fetchone()
    assert found is not None
    return found[0]


def _stint_totals(conn: sqlite3.Connection) -> dict[int, StintStrength]:
    """Return the time on ice by strength and the merged shift count that the stints give."""
    inputs = game_inputs(conn, GAME)
    assert inputs is not None
    goalies = {player for player, position in inputs.positions.items() if position == GOALIE}
    shifts = merged_shift_counts(inputs.intervals, goalies)
    built = build_game_stints(conn, GAME)
    assert built is not None
    return stint_strengths(built.stints.stints, shifts)


def _espn_row(
    team: str, espn_id: int, name: str, mine: StintStrength, **over: int
) -> EspnSkaterToi:
    """Return an ESPN line of one skater, from the totals that the stints give."""
    values = {
        "toi": mine.es_seconds + mine.pp_seconds + mine.sh_seconds,
        "pp_toi": mine.pp_seconds,
        "sh_toi": mine.sh_seconds,
        "es_toi": mine.es_seconds,
        "shifts": mine.shifts,
    }
    values.update(over)
    return EspnSkaterToi(team, espn_id, name, **values)


def _named_game(conn: sqlite3.Connection) -> tuple[int, int]:
    """Store a game whose home skater and away skater both have a name, and return their ids."""
    _boxscore(conn)
    _store(conn, LATE)
    home, away = _skater_of(conn, "EDM"), _skater_of(conn, "LAK")
    conn.executemany(
        "INSERT INTO players (nhl_id, full_name, position, team, fetched_at) VALUES (?,?,?,?,?)",
        [
            (home, "Connor McDavid", None, "EDM", LATE.isoformat()),
            (away, "Anze Kopitar", None, "LAK", LATE.isoformat()),
        ],
    )
    return home, away


def test_the_strength_time_and_the_shift_count_of_the_stints_pass_the_check(
    conn: sqlite3.Connection,
) -> None:
    home, away = _named_game(conn)
    totals = _stint_totals(conn)
    _espn(
        conn,
        EspnSummary(
            (
                _espn_row("EDM", 1, "Connor McDavid", totals[home]),
                _espn_row("LAK", 2, "Anze Kopitar", totals[away]),
            )
        ),
    )
    result = reconcile_game(conn, GAME, LATE)
    assert result is not None
    assert _note(conn, "strength_toi") == {
        "check": "strength_toi",
        "passed": True,
        "detail": {"tolerance": STRENGTH_TOI_TOLERANCE_S, "checked": 2},
    }


def test_a_strength_time_that_differs_fails_the_strength_check(conn: sqlite3.Connection) -> None:
    home, _ = _named_game(conn)
    mine = _stint_totals(conn)[home]
    over = _espn_row(
        "EDM", 1, "Connor McDavid", mine, es_toi=mine.es_seconds + STRENGTH_TOI_TOLERANCE_S + 1
    )
    _espn(conn, EspnSummary((over,)))
    reconcile_game(conn, GAME, LATE)
    detail = _note(conn, "strength_toi")["detail"]
    assert detail["total"] == 1
    assert detail["skaters"][0]["strength"] == "ES"
    assert detail["skaters"][0]["player"] == home


def test_a_shift_count_that_differs_by_more_than_one_fails_the_strength_check(
    conn: sqlite3.Connection,
) -> None:
    home, _ = _named_game(conn)
    mine = _stint_totals(conn)[home]
    _espn(conn, EspnSummary((_espn_row("EDM", 1, "Connor McDavid", mine, shifts=mine.shifts + 2),)))
    reconcile_game(conn, GAME, LATE)
    entry = _note(conn, "strength_toi")["detail"]["skaters"][0]
    assert entry["reason"] == "shifts"
    assert entry["stints"] == mine.shifts
    assert entry["espn"] == mine.shifts + 2


def _failed_espn(conn: sqlite3.Connection, when: datetime) -> None:
    """Record an ESPN read of the game that failed to answer."""
    record_observation(
        conn,
        Fetch(
            ESPN_SUMMARY,
            "https://example.test/e",
            when,
            HTTP_ERROR,
            "espn_summary:1",
            str(GAME),
            error="503 from the source",
        ),
    )


def test_a_failed_newest_espn_read_fails_the_strength_check(conn: sqlite3.Connection) -> None:
    """A failure is not the same as no summary, and it is not a pass."""
    _boxscore(conn)
    _store(conn, LATE)
    _failed_espn(conn, LATE)
    reconcile_game(conn, GAME, LATE)
    note = _note(conn, "strength_toi")
    assert note["passed"] is False
    assert "status http_error" in note["detail"]["reason"]


def test_an_older_summary_does_not_hide_a_failed_newest_espn_read(
    conn: sqlite3.Connection,
) -> None:
    home, _ = _named_game(conn)
    mine = _stint_totals(conn)[home]
    _espn(conn, EspnSummary((_espn_row("EDM", 1, "Connor McDavid", mine),)))
    _failed_espn(conn, LATE + timedelta(days=1))
    reconcile_game(conn, GAME, LATE + timedelta(days=1))
    note = _note(conn, "strength_toi")
    assert note["passed"] is False
    assert "status http_error" in note["detail"]["reason"]


def test_an_espn_name_that_no_skater_of_the_game_has_fails_the_strength_check(
    conn: sqlite3.Connection,
) -> None:
    home, _ = _named_game(conn)
    mine = _stint_totals(conn)[home]
    rows = (
        _espn_row("EDM", 1, "Connor McDavid", mine),
        _espn_row("EDM", 2, "Ghost Player", mine),
    )
    _espn(conn, EspnSummary(rows))
    reconcile_game(conn, GAME, LATE)
    entry = _note(conn, "strength_toi")["detail"]["skaters"][0]
    assert entry["name"] == "Ghost Player"
    assert entry["reason"] == "no single skater of the team has the name"


def test_a_shift_chart_with_no_roster_name_fails_the_strength_check(
    conn: sqlite3.Connection,
) -> None:
    """No player catalog row gives a name, so no ESPN skater joins, and each row says why."""
    _boxscore(conn)
    _store(conn, LATE)
    _espn(conn, parse_summary(_json("espn/summary_401803060.json"), "401803060"))
    reconcile_game(conn, GAME, LATE)
    note = _note(conn, "strength_toi")
    assert note["passed"] is False
    assert note["detail"]["checked"] == 0
    assert note["detail"]["total"] >= 1
    reasons = {entry["reason"] for entry in note["detail"]["skaters"]}
    assert reasons == {"no single skater of the team has the name"}


def test_a_boxscore_line_with_no_time_on_ice_fails_the_shift_check(
    conn: sqlite3.Connection,
) -> None:
    """The revision column is nullable, so a line without a time is a refused line, not a crash."""
    _boxscore(conn)
    _store(conn, LATE)
    player = _skater_of(conn, "EDM")
    conn.execute("UPDATE skater_game_revisions SET toi_seconds = NULL WHERE nhl_id = ?", (player,))
    reconcile_game(conn, GAME, LATE)
    note = _note(conn, "shift_toi")
    assert note["passed"] is False
    assert note["detail"] == {
        "reason": "the newest boxscore revision gives no time on ice for a skater",
        "players": [player],
    }


def test_a_shift_time_that_differs_from_the_boxscore_fails_the_shift_check(
    conn: sqlite3.Connection,
) -> None:
    """The last shift of a skater goes, and the merged time of that skater is short."""
    _boxscore(conn)
    _store(conn, LATE)
    player = _skater_of(conn, "EDM")
    conn.execute(
        "DELETE FROM shifts WHERE rowid = (SELECT MAX(rowid) FROM shifts WHERE player_id = ?)",
        (player,),
    )
    reconcile_game(conn, GAME, LATE)
    detail = _note(conn, "shift_toi")["detail"]
    assert detail["total"] >= 1
    assert player in {row["player"] for row in detail["skaters"]}
    assert detail["skaters"][0]["difference"] < 0
