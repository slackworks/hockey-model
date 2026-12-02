"""Tests for the estimators of the #78 joint test in scripts/research/."""

import math
import random

import pytest
from market_gap_support import features


def test_decayed_share_with_equal_weights_is_the_pooled_share() -> None:
    share = features.decayed_share([(3.0, 1.0), (1.0, 3.0), (2.0, 2.0)], 1e9, 0.0)
    assert share == pytest.approx(0.5)


def test_decayed_share_weighs_the_newest_game_most() -> None:
    newest_first = [(3.0, 1.0), (1.0, 3.0)]
    # A half-life of one game gives the older game half the weight of the newest.
    assert features.decayed_share(newest_first, 1.0, 0.0) == pytest.approx((3 + 0.5) / (4 + 2))


def test_decayed_share_prior_pulls_toward_one_half() -> None:
    alone = features.decayed_share([(4.0, 0.0)], 10.0, 0.0)
    shrunk = features.decayed_share([(4.0, 0.0)], 10.0, 12.0)
    assert alone == pytest.approx(1.0)
    assert shrunk == pytest.approx((4 + 6) / (4 + 12))


def test_decayed_share_without_games_is_the_prior_or_nothing() -> None:
    assert features.decayed_share([], 10.0, 5.0) == pytest.approx(0.5)
    assert features.decayed_share([], 10.0, 0.0) is None


def _league(strength: dict[str, float], games: int, seed: int) -> list:
    rng = random.Random(seed)
    teams = list(strength)
    rows = []
    for _ in range(games):
        home, away = rng.sample(teams, 2)
        for attack, defend, at_home in ((home, away, True), (away, home, False)):
            rate = math.exp(1.0 + 0.1 * at_home + strength[attack] - strength[defend])
            rows.append(features.RatingRow(attack, defend, at_home, rate, 0.0))
    return rows


def test_ratings_recover_the_order_of_the_teams() -> None:
    truth = {"A": 0.3, "B": 0.1, "C": -0.1, "D": -0.3}
    ratings = features.fit_ratings(_league(truth, 400, 1), ridge=0.1, half_life_days=1e9)
    net = {t: ratings.offense[t] + ratings.defense[t] for t in truth}
    assert sorted(net, key=net.__getitem__) == ["D", "C", "B", "A"]
    assert ratings.home == pytest.approx(0.1, abs=0.02)
    assert ratings.difference("A", "D") > 0 > ratings.difference("D", "A")


def test_ratings_do_not_depend_on_team_labels() -> None:
    truth = {"A": 0.3, "B": 0.0, "C": -0.3}
    rows = _league(truth, 90, 2)
    swap = {"A": "C", "B": "A", "C": "B"}
    renamed = [
        features.RatingRow(swap[r.attack], swap[r.defend], r.home, r.value, r.age_days)
        for r in rows
    ]
    first = features.fit_ratings(rows, ridge=4.0, half_life_days=120.0)
    second = features.fit_ratings(renamed, ridge=4.0, half_life_days=120.0)
    assert second.difference("C", "B") == pytest.approx(first.difference("A", "C"), abs=1e-5)


def test_ratings_give_a_team_without_games_no_strength() -> None:
    ratings = features.fit_ratings(_league({"A": 0.2, "B": -0.2}, 30, 3), 1.0, 120.0)
    assert ratings.difference("NEW", "NEW2") == 0.0


def test_ratings_without_rows_are_neutral() -> None:
    ratings = features.fit_ratings([], ridge=1.0, half_life_days=120.0)
    assert ratings.difference("A", "B") == 0.0
    assert math.isfinite(ratings.mean("A", "B", home=True))


def test_goalie_posterior_without_history_is_the_prior() -> None:
    assert features.posterior_mean([], 0.05, 100.0, None) == pytest.approx(0.05)


def test_goalie_posterior_trusts_more_exposure_more() -> None:
    short = [(3.0, 2, 0.0)]
    long = short * 50
    prior = 0.0
    observed = (3.0 - 2) / 3.0
    near = features.posterior_mean(long, prior, 100.0, None)
    far = features.posterior_mean(short, prior, 100.0, None)
    assert prior < far < near < observed


def test_goalie_posterior_decays_old_games() -> None:
    old_good = [(3.0, 0, 3650.0)]
    decayed = features.posterior_mean(old_good, 0.0, 10.0, 365.0)
    kept = features.posterior_mean(old_good, 0.0, 10.0, None)
    assert 0.0 < decayed < kept


def test_goalie_prior_fit_recovers_the_simulated_prior() -> None:
    rng = random.Random(4)
    new_mean, known_mean, strength = -0.08, 0.02, 200.0
    seasons = []
    for index in range(4000):
        new = index % 4 == 0
        exposure = rng.uniform(20.0, 160.0)
        talent = rng.gauss(new_mean if new else known_mean, math.sqrt(1 / strength))
        saved = rng.gauss(talent * exposure, math.sqrt(exposure))
        seasons.append(features.GoalieSeason(saved, exposure, new))
    prior = features.fit_goalie_prior(seasons)
    assert prior.new_mean == pytest.approx(new_mean, abs=0.015)
    assert prior.known_mean == pytest.approx(known_mean, abs=0.01)
    assert prior.strength == pytest.approx(strength, rel=0.25)


def test_goalie_prior_fit_refuses_an_empty_list() -> None:
    with pytest.raises(ValueError, match="no goalie seasons"):
        features.fit_goalie_prior([])


def test_goal_log_score_is_lower_for_the_true_mean() -> None:
    goals = [2, 3, 4, 3]
    true = features.goal_log_score([3.0] * 4, goals)
    wrong = features.goal_log_score([6.0] * 4, goals)
    assert true < wrong
