"""Tests for the checks that a model report passes before an upload (#453).

The numbers of the checks are those of docs/design/model-report.md, "Checks before an upload".
"""

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from model_report_support import model_game, model_report

from hockey_model.model_report import model_report_file
from hockey_model.model_report_checks import check_upload
from hockey_model.types import HockeyModelError

_MODEL = model_report()["models"]["win"]


def _check(report: dict[str, Any]) -> None:
    check_upload(report, model_report_file(report))


def _dist(mean: float = 1.0, low: int = 0, pmf: tuple[float, ...] = (0.4, 0.6)) -> dict[str, Any]:
    return {"mean": mean, "min": low, "pmf": list(pmf)}


def _score(**changes: Any) -> dict[str, Any]:
    view = {
        "home_goals": _dist(),
        "away_goals": _dist(),
        "total": _dist(),
        # A margin is home minus away, so it can be negative.
        "margin": _dist(mean=-0.5, low=-1),
    }
    score: dict[str, Any] = {
        "regulation_result": {"home": 0.4, "draw": 0.2, "away": 0.4},
        "regulation": view,
        "final": view,
    }
    score.update(changes)
    return score


def _scored_report(score: dict[str, Any]) -> dict[str, Any]:
    models = {"win": _MODEL, "score": _MODEL}
    return model_report(model_game(score=score), models=models)


def _skater(stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "nhl_id": 1,
        "name": "A Skater",
        "team": "MTL",
        "position": "C",
        "dress_probability": None,
        "toi": {"all": {"mean": 900.0, "sd": 60.0}},
        "stats": stats,
    }


def _goalie(**fields: Any) -> dict[str, Any]:
    goalie: dict[str, Any] = {
        "nhl_id": 2,
        "name": "A Goalie",
        "status": "unknown",
        "source": "model_guess",
        "read_at": None,
        "start_probability": None,
        "team_win_if_starts": None,
    }
    goalie.update(fields)
    return goalie


def test_a_complete_report_passes() -> None:
    _check(model_report(model_game(goalies={"home": [_goalie()], "away": []})))
    _check(_scored_report(_score()))


def test_a_report_that_fails_the_schema_is_refused() -> None:
    with pytest.raises(HockeyModelError, match="model_report.schema.json"):
        _check(model_report(model_game(extra="field")))


def test_a_pmf_that_does_not_sum_to_one_is_refused() -> None:
    score = _score()
    score["final"] = {**score["final"], "total": _dist(pmf=(0.4, 0.59))}
    with pytest.raises(HockeyModelError, match="pmf of total sums to 0.99"):
        _check(_scored_report(score))


@given(st.floats(min_value=-9e-7, max_value=9e-7))
def test_a_pmf_within_the_tolerance_passes(error: float) -> None:
    score = _score()
    score["final"] = {**score["final"], "total": _dist(pmf=(0.4, 0.6 + error))}
    _check(_scored_report(score))


@pytest.mark.parametrize(
    ("win", "message"),
    [
        ({"home": 0.42, "away": 0.57, "interval": None}, "win.home and win.away sum to"),
        (
            {
                "home": 0.42,
                "away": 0.58,
                "interval": {
                    "home_low": 0.43,
                    "home_high": 0.48,
                    "away_low": 0.52,
                    "away_high": 0.64,
                },
            },
            "the home interval",
        ),
        (
            {
                "home": 0.42,
                "away": 0.58,
                "interval": {
                    "home_low": 0.36,
                    "home_high": 0.48,
                    "away_low": 0.52,
                    "away_high": 0.57,
                },
            },
            "the away interval",
        ),
    ],
)
def test_win_numbers_that_disagree_are_refused(win: dict[str, Any], message: str) -> None:
    with pytest.raises(HockeyModelError, match=message):
        _check(model_report(model_game(win=win)))


def test_regulation_results_that_do_not_sum_to_one_are_refused() -> None:
    score = _score(regulation_result={"home": 0.4, "draw": 0.3, "away": 0.4})
    with pytest.raises(HockeyModelError, match="regulation_result sums to 1.1"):
        _check(_scored_report(score))


@pytest.mark.parametrize("dist", [_dist(mean=-0.1), _dist(low=-1)])
def test_a_negative_count_is_refused(dist: dict[str, Any]) -> None:
    score = _score()
    score["final"] = {**score["final"], "total": dist}
    with pytest.raises(HockeyModelError, match="total is a count"):
        _check(_scored_report(score))


def test_plus_minus_can_be_negative() -> None:
    skater = _skater({"plus_minus": _dist(mean=-1.0, low=-3)})
    models = {"win": _MODEL, "player": _MODEL}
    _check(model_report(model_game(skaters=[skater]), models=models))


def test_a_game_listed_twice_is_refused() -> None:
    with pytest.raises(HockeyModelError, match="game_id 7 appears twice"):
        _check(model_report(model_game(7), model_game(7)))


def test_a_file_name_of_another_day_is_refused() -> None:
    report = model_report()
    with pytest.raises(HockeyModelError, match="file name"):
        check_upload(report, "model-report-2026-11-05-202013Z.json")


@pytest.mark.parametrize(
    ("game", "model"),
    [
        (model_game(score=_score()), "models.score"),
        (
            model_game(
                goalies={
                    "home": [
                        _goalie(
                            forecast={
                                "shots_against": _dist(),
                                "saves": _dist(),
                                "goals_against": _dist(),
                                "save_probability": 0.9,
                                "shutout": 0.05,
                                "toi": {"mean": 3600.0, "sd": 60.0},
                            }
                        )
                    ],
                    "away": [],
                }
            ),
            "models.goalie",
        ),
        (model_game(skaters=[_skater({"goals": _dist()})]), "models.player"),
    ],
)
def test_a_block_without_its_model_is_refused(game: dict[str, Any], model: str) -> None:
    with pytest.raises(HockeyModelError, match=model):
        _check(model_report(game))


@pytest.mark.parametrize(
    "character", ["\x00", "\n", "\x1b", "\x7f", "\x85", "\u061c", "\u200f", "\u202e", "\u2066"]
)
def test_a_control_or_direction_character_is_refused(character: str) -> None:
    note = {"kind": "late_run", "team": None, "note": f"a{character}b"}
    with pytest.raises(HockeyModelError, match="control or text direction character"):
        _check(model_report(model_game(missing=[note])))
    goalie = _goalie(name=f"A{character}Goalie")
    with pytest.raises(HockeyModelError, match="control or text direction character"):
        _check(model_report(model_game(goalies={"home": [goalie], "away": []})))


def test_a_name_with_accents_passes() -> None:
    goalie = _goalie(name="Juuse Säros – François")
    _check(model_report(model_game(goalies={"home": [goalie], "away": []})))


def test_an_empty_report_needs_a_score_day_read() -> None:
    """Without the read, an empty build looks like a day with no game (#473)."""
    _check(model_report())
    with pytest.raises(HockeyModelError, match="score_day"):
        _check(model_report(score_day=None))


def test_a_report_with_games_needs_no_score_day_read() -> None:
    _check(model_report(model_game(), score_day=None))


def test_every_problem_is_named() -> None:
    win = {"home": 0.5, "away": 0.4, "interval": None}
    with pytest.raises(HockeyModelError) as raised:
        _check(model_report(model_game(7, win=win), model_game(7)))
    assert "appears twice" in str(raised.value)
    assert "sum to" in str(raised.value)
