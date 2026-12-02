"""Property tests and guard tests for the estimators of the #78 joint test."""

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from market_gap_support import features
from scipy.stats import poisson

XG = st.floats(min_value=0.0, max_value=10.0)
GAMES = st.lists(st.tuples(XG, XG), min_size=1, max_size=30)
APPEARANCE = st.tuples(XG, st.integers(0, 10), st.floats(0.0, 3000.0))
APPEARANCES = st.lists(APPEARANCE, max_size=30)


@given(games=GAMES, half_life=st.floats(1.0, 80.0), prior=st.floats(0.1, 100.0))
def test_decayed_share_stays_between_zero_and_one(games, half_life, prior) -> None:
    share = features.decayed_share(games, half_life, prior)
    assert share is not None
    assert -1e-9 <= share <= 1 + 1e-9


@given(games=GAMES, half_life=st.floats(1.0, 80.0), prior=st.floats(0.1, 50.0))
def test_a_stronger_prior_moves_the_share_toward_one_half(games, half_life, prior) -> None:
    near = features.decayed_share(games, half_life, prior * 2)
    far = features.decayed_share(games, half_life, prior)
    assert near is not None and far is not None
    assert abs(near - 0.5) <= abs(far - 0.5) + 1e-9


def test_decayed_share_refuses_negative_expected_goals() -> None:
    with pytest.raises(ValueError, match="negative expected goals"):
        features.decayed_share([(-1.0, 2.0)], 10.0, 0.0)


@given(pairs=st.lists(st.tuples(st.floats(0.1, 9.0), st.integers(0, 12)), min_size=1, max_size=20))
def test_goal_log_score_is_the_mean_poisson_loss(pairs) -> None:
    means = [m for m, _ in pairs]
    goals = [g for _, g in pairs]
    expected = -sum(poisson.logpmf(goals, means)) / len(goals)
    assert features.goal_log_score(means, goals) == pytest.approx(expected)


def test_goal_log_score_refuses_a_mean_that_is_not_positive() -> None:
    with pytest.raises(ValueError, match="must be above zero"):
        features.goal_log_score([0.0], [1])


@given(appearances=APPEARANCES, mean=st.floats(-0.2, 0.2), strength=st.floats(1.0, 500.0))
def test_the_posterior_lies_between_the_prior_and_the_observed_rate(
    appearances, mean, strength
) -> None:
    talent, variance = features.posterior(appearances, mean, strength, None)
    saved = sum(xg - goals for xg, goals, _ in appearances)
    exposure = sum(xg for xg, _, _ in appearances)
    assert variance == pytest.approx(1.0 / (exposure + strength))
    if exposure > 0.01:
        low, high = sorted((mean, saved / exposure))
        assert low - 1e-9 <= talent <= high + 1e-9


def _rows(seed: int) -> list:
    rng = random.Random(seed)
    teams = ("A", "B", "C", "D")
    rows = []
    for _ in range(40):
        home, away = rng.sample(teams, 2)
        rows.append(features.RatingRow(home, away, True, rng.uniform(0.5, 5.0), 1.0))
        rows.append(features.RatingRow(away, home, False, rng.uniform(0.5, 5.0), 1.0))
    return rows


@settings(max_examples=20, deadline=None)
@given(seed=st.integers(0, 10_000))
def test_the_order_of_the_rows_does_not_change_the_ratings(seed) -> None:
    rows = _rows(seed)
    shuffled = random.Random(seed + 1).sample(rows, len(rows))
    first = features.fit_ratings(rows, 4.0, 120.0)
    second = features.fit_ratings(shuffled, 4.0, 120.0)
    assert second.difference("A", "B") == pytest.approx(first.difference("A", "B"), abs=1e-4)


@settings(max_examples=20, deadline=None)
@given(seed=st.integers(0, 10_000))
def test_a_larger_ridge_gives_smaller_ratings(seed) -> None:
    rows = _rows(seed)

    def size(ridge: float) -> float:
        fit = features.fit_ratings(rows, ridge, 120.0)
        return sum(v**2 for v in (*fit.offense.values(), *fit.defense.values()))

    assert size(16.0) <= size(1.0) + 1e-6


def test_a_goalie_prior_on_a_bound_is_refused() -> None:
    # Every goalie saves far more than the bound of the prior mean allows.
    seasons = [features.GoalieSeason(500.0, 100.0, new) for new in (True, False)]
    with pytest.raises(ValueError, match="on a bound"):
        features.fit_goalie_prior(seasons)
