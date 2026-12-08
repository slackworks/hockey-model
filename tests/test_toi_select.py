"""Tests of the selection of the half-life and the prior of the ice time forecast (#55)."""

import pytest
from toi_support import skater_game

from hockey_model.backtest.toi_select import GRID, select_settings, selection_seasons
from hockey_model.player_model.toi_state import Series, Settings

TRAIN = (20232024, 20232024)
# The two training seasons of 2023-24.
WARM = (20212022, 20222023)


def _warmup() -> list:
    return [skater_game(day, season=s, seconds=900) for s in WARM for day in range(10)]


def test_the_grid_is_the_registered_one() -> None:
    assert len(GRID) == 7 * 6
    assert {s.half_life for s in GRID} == {1, 2, 3, 5, 8, 13, 21}
    assert {s.prior for s in GRID} == {0, 0.5, 1, 2, 4, 8}


def test_a_steady_role_after_each_change_prefers_a_short_memory() -> None:
    # The role changes every 20 games, so old games mislead.
    games = [
        skater_game(day, season=20232024, seconds=600 if (day // 20) % 2 else 1200)
        for day in range(120)
    ]

    found = select_settings([*_warmup(), *games], TRAIN)

    assert found[Series.ALL].settings == Settings(1, 0)
    assert found[Series.ALL].games == 120


def test_noise_around_one_level_prefers_a_long_memory() -> None:
    games = [
        skater_game(day, season=20232024, seconds=700 if day % 2 else 1100) for day in range(120)
    ]

    found = select_settings([*_warmup(), *games], TRAIN)

    assert found[Series.ALL].settings.half_life == 21


def test_each_series_gets_its_own_choice() -> None:
    games = [
        skater_game(day, season=20232024, seconds=900, split=(800, 100, 0)) for day in range(40)
    ]
    warmup = [skater_game(day, season=s, split=(800, 100, 0)) for s in WARM for day in range(10)]

    found = select_settings([*warmup, *games], TRAIN)

    assert set(found) == set(Series)
    assert found[Series.PP].mae == pytest.approx(0.0)


def test_a_later_season_takes_no_part() -> None:
    games = [skater_game(day, season=20232024, seconds=900) for day in range(40)]
    later = [skater_game(day, season=20242025, seconds=day * 50) for day in range(40)]

    assert select_settings([*_warmup(), *games, *later], TRAIN) == select_settings(
        [*_warmup(), *games], TRAIN
    )


def test_a_season_with_no_earlier_season_names_the_fix() -> None:
    games = [skater_game(day, season=20232024) for day in range(4)]

    with pytest.raises(ValueError, match="no skater game in season 20212022"):
        select_settings(games, TRAIN)


def test_selection_starts_at_the_first_season_with_two_training_seasons() -> None:
    warm = _warmup()
    games = [warm[0], warm[10], *[skater_game(day, season=20232024) for day in range(2)]]

    assert selection_seasons(games, TRAIN) == (20232024, 20232024)


def test_no_full_season_names_the_fix() -> None:
    with pytest.raises(ValueError, match="no season of 20232024 to 20232024 has the two"):
        selection_seasons([skater_game(1, season=20232024)], TRAIN)
