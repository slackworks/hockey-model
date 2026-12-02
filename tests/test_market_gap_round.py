"""Tests for the walk-forward scoring and the report of the #78 joint test."""

import json
import random
import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from market_gap_support import round_script, score
from seeding import add_game, add_goalie, add_goalie_form, add_team_form, fresh_store, utc

from hockey_model.game_model.features import GoalieMode
from hockey_model.game_model.training import TrainingRow, training_rows

TEAMS = ("TOR", "BOS", "MTL", "OTT")
SEASONS = (20232024, 20242025, 20252026)
GAMES_PER_SEASON = 96
NAMES = ("xg_form", "rest")


def _seed(conn: sqlite3.Connection) -> None:
    """Store three small seasons in which the earlier a team is listed, the stronger it is."""
    rng = random.Random(7)
    game_id = 0
    for year, season in enumerate(SEASONS):
        start = utc(f"{2023 + year}-10-01T00:00")
        for number in range(GAMES_PER_SEASON):
            game_id += 1
            home, away = rng.sample(TEAMS, 2)
            edge = (TEAMS.index(away) - TEAMS.index(home)) * 0.4
            won = rng.random() < 0.5 + edge / 3
            when = (start + timedelta(days=number)).strftime("%Y-%m-%dT%H:%M")
            score_line = (4, 2) if won else (2, 4)
            add_game(conn, game_id, when, home, away, season=season, score=score_line)
            made = 2.5 + edge / 2 + rng.random() / 2
            add_team_form(conn, game_id, home, made, 2.5)
            add_team_form(conn, game_id, away, 2.5, made)
            for team, goalie, goals in ((home, 1, 2 if won else 4), (away, 5, 4 if won else 2)):
                nhl_id = goalie * 100 + TEAMS.index(team)
                add_goalie(conn, game_id, team, nhl_id, f"Goalie {nhl_id}")
                add_goalie_form(conn, game_id, nhl_id, 3.0, goals)


@pytest.fixture(scope="module")
def conn(tmp_path_factory: pytest.TempPathFactory):
    with fresh_store(tmp_path_factory.mktemp("round")) as connection:
        _seed(connection)
        yield connection


@pytest.fixture(scope="module")
def rows(conn: sqlite3.Connection) -> dict[GoalieMode, list[TrainingRow]]:
    return {
        mode: training_rows(conn, SEASONS[0], SEASONS[-1], mode, SEASONS[0], names=NAMES)
        for mode in GoalieMode
        if mode is not GoalieMode.READS
    }


def test_a_candidate_equal_to_the_reference_differs_by_zero(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL]
    probs = score.walk_forward(actual, actual, NAMES, SEASONS[1:], SEASONS[0])
    result = score.compare(probs, probs, actual, SEASONS[2:])
    assert result["difference"] == 0.0
    assert result["games"] == GAMES_PER_SEASON


def test_walk_forward_fits_only_earlier_seasons(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL]
    changed = [
        TrainingRow(r.game, r.features, not r.home_won) if r.game.season == SEASONS[2] else r
        for r in actual
    ]
    first = score.walk_forward(actual, actual, NAMES, SEASONS[2:], SEASONS[0])
    second = score.walk_forward(changed, changed, NAMES, SEASONS[2:], SEASONS[0])
    assert first == second


def test_walk_forward_refuses_a_season_with_no_earlier_games(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL]
    with pytest.raises(ValueError, match="no games to fit before season"):
        score.walk_forward(actual, actual, NAMES, SEASONS[:1], SEASONS[0])


def test_scoring_leaves_out_playoff_games(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL]
    playoff = [
        TrainingRow(replace(r.game, game_type=3), r.features, r.home_won)
        if r.game.season == SEASONS[2]
        else r
        for r in actual
    ]
    assert score.walk_forward(playoff, playoff, NAMES, SEASONS[2:], SEASONS[0]) == {}


def test_add_values_keeps_the_stored_features(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL][:2]
    values = {r.game.game_id: float(r.game.game_id) for r in actual}
    added = score.add_values(actual, {"extra": values})
    assert added[1].features.values["extra"] == actual[1].game.game_id
    assert added[1].features.values["rest"] == actual[1].features.values["rest"]


SMALL = round_script.RoundPlan(
    fit_first=SEASONS[0],
    tune=(SEASONS[1], SEASONS[1]),
    scored=(SEASONS[2], SEASONS[2]),
    windows=(("2025-26", (SEASONS[2],)),),
    decay_half_lives=(5.0, 20.0),
    decay_priors=(0.0,),
    ridges=(1.0,),
    rating_half_lives=(120.0,),
    goalie_half_lives=(None, 365.0),
)


@pytest.fixture(scope="module")
def result(conn: sqlite3.Connection, rows: dict) -> tuple:
    return round_script.run_round(conn, rows[GoalieMode.ACTUAL], rows[GoalieMode.GUESS], SMALL)


def test_the_report_matches_its_schema(result: tuple) -> None:
    report, _ = result
    round_script.check_report(report)
    assert report["label"] == "exploratory"
    arms = {a["arm"] for a in report["comparisons"]}
    assert {"joint", "joint_guess", "recency", "ratings_replace", "ratings_add", "goalie"} <= arms


def test_the_tuning_choice_comes_from_the_grid(result: tuple) -> None:
    report, _ = result
    tuning = report["tuning"]
    assert tuning["recency"]["half_life_games"] in SMALL.decay_half_lives
    assert tuning["goalie"]["half_life_days"] in SMALL.goalie_half_lives
    assert len(tuning["recency"]["grid"]) == 2


def test_the_game_records_name_the_reference_and_the_joint_runs(result: tuple) -> None:
    _, records = result
    assert {r.run for r in records} == {"elo", "reference", "joint", "joint_guess"}
    assert len({r.game_id for r in records}) == GAMES_PER_SEASON


def test_main_writes_a_report_and_a_csv(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    with fresh_store(tmp_path) as connection:
        _seed(connection)
        connection.commit()
    out = tmp_path / "out"
    round_script.main(["--db", str(tmp_path / "store.db"), "--out-dir", str(out)], SMALL)
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["games_csv_sha256"]
    assert (out / "games.csv").read_text(encoding="utf-8").startswith("game_id,")
    assert "joint" in capsys.readouterr().out


@given(seed=st.integers(0, 10_000))
@settings(max_examples=25, deadline=None)
def test_the_scored_order_does_not_depend_on_the_input_order(rows: dict, seed: int) -> None:
    actual = rows[GoalieMode.ACTUAL]
    probs = {r.game.game_id: 0.5 for r in actual}
    shuffled = random.Random(seed).sample(actual, len(actual))
    expected = score.ordered_games(probs, actual, SEASONS[1:])
    assert score.ordered_games(probs, shuffled, SEASONS[1:]) == expected


@given(count=st.integers(0, 40), value=st.floats(-5.0, 5.0))
@settings(max_examples=25, deadline=None)
def test_add_values_keeps_the_rows_and_their_order(rows: dict, count: int, value: float) -> None:
    some = rows[GoalieMode.ACTUAL][:count]
    added = score.add_values(some, {"extra": {r.game.game_id: value for r in some}})
    assert [r.game for r in added] == [r.game for r in some]
    assert all(r.features.values["extra"] == value for r in added)


def test_a_season_score_reads_no_row_of_that_season_or_later(rows: dict) -> None:
    actual = rows[GoalieMode.ACTUAL]
    earlier = [r for r in actual if r.game.season < SEASONS[1]]
    full = score.walk_forward(actual, actual, NAMES, SEASONS[1:2], SEASONS[0])
    assert score.walk_forward(earlier, actual, NAMES, SEASONS[1:2], SEASONS[0]) == full
