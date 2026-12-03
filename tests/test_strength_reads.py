"""Tests for the reader of the strength totals of reconciled games (#41)."""

import sqlite3

import pytest
from events_support import GAME, reconciled_game
from seeding import add_game

from hockey_model.game_model.strength_classes import StrengthClass, mirror
from hockey_model.store.strength_reads import (
    BAD_GOAL,
    NO_OWNER,
    NO_STINTS,
    NOT_RECONCILED_TOTALS,
    strength_games,
)


def test_a_reconciled_game_gives_totals_that_reconcile(store: sqlite3.Connection) -> None:
    reconciled_game(store)

    found = strength_games(store)

    (game,) = found.games
    assert (game.game_id, game.season, game.home, game.away) == (GAME, 20252026, "EDM", "LAK")
    home, away = game.home_totals, game.away_totals
    assert {mirror(c): s for c, s in home.seconds.items()} == dict(away.seconds)
    # The final score is 3 to 4 after a shootout, so each side has three goals in play.
    assert (sum(home.goals.values()), sum(away.goals.values())) == (3, 3)
    # Regulation plus a full overtime.
    assert sum(home.seconds.values()) == 3900
    assert home.seconds[StrengthClass.PP1] > 0
    assert found.excluded == {}


def test_a_final_game_with_no_event_status_is_counted(store: sqlite3.Connection) -> None:
    add_game(store, 2025020001, "2025-10-08T23:00:00.000000+00:00", home="EDM", away="LAK")

    found = strength_games(store)

    assert found.games == ()
    assert found.excluded == {(20252026, "no event status"): 1}


@pytest.mark.parametrize("status", ["incomplete", "provisional"])
def test_a_game_that_is_not_reconciled_is_counted(store: sqlite3.Connection, status: str) -> None:
    reconciled_game(store)
    store.execute("UPDATE event_status SET status = ?", (status,))

    found = strength_games(store)

    assert found.games == ()
    assert found.excluded == {(20252026, f"status {status}"): 1}


def test_a_game_whose_goals_do_not_match_the_score_is_counted(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE games SET home_score = 5")

    found = strength_games(store)

    assert found.games == ()
    assert found.excluded == {(20252026, NOT_RECONCILED_TOTALS): 1}
    ((game_id, detail),) = found.faults
    assert game_id == GAME
    assert "the home goals of the stints are 3" in detail


def test_a_goal_with_an_unknown_team_is_counted(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE pbp_events SET owner_team = NULL WHERE type = 'goal'")

    found = strength_games(store)

    assert found.excluded == {(20252026, BAD_GOAL): 1}


def test_a_goal_with_no_situation_code_is_counted(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE pbp_events SET situation_code = NULL WHERE type = 'goal'")

    assert strength_games(store).excluded == {(20252026, BAD_GOAL): 1}


def test_a_goal_outside_every_stint_is_counted(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE pbp_events SET game_second = 99999 WHERE type = 'goal'")

    found = strength_games(store)

    assert found.excluded == {(20252026, NO_OWNER): 1}
    assert "run store reconcile again" in found.faults[0][1]


def test_a_reconciled_game_with_no_stints_has_its_own_reason(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("DELETE FROM stints")

    assert strength_games(store).excluded == {(20252026, NO_STINTS): 1}


def test_stints_that_stop_short_of_the_game_are_counted(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("DELETE FROM stints WHERE period = 1")
    store.execute("DELETE FROM pbp_events WHERE type = 'goal' AND period = 1")
    store.execute(
        "UPDATE games SET home_score = (SELECT COUNT(1) FROM pbp_events WHERE type = 'goal'"
        " AND period_type != 'SO' AND owner_team = 'EDM'), away_score = 1 + (SELECT COUNT(1)"
        " FROM pbp_events WHERE type = 'goal' AND period_type != 'SO' AND owner_team = 'LAK')"
    )

    found = strength_games(store)

    assert found.excluded == {(20252026, NOT_RECONCILED_TOTALS): 1}
    assert "seconds, and the game played 3900" in found.faults[0][1]


def test_a_damaged_player_list_names_the_game(store: sqlite3.Connection) -> None:
    reconciled_game(store)
    store.execute("UPDATE stints SET home_skaters = 'x'")

    with pytest.raises(ValueError, match=f"stints of game {GAME}"):
        strength_games(store)


def test_the_reader_works_on_a_read_only_connection(store: sqlite3.Connection, tmp_path) -> None:
    reconciled_game(store)
    store.commit()
    consumer = sqlite3.connect(f"file:{tmp_path / 'store.db'}?mode=ro", uri=True)

    assert len(strength_games(consumer).games) == 1
    consumer.close()
