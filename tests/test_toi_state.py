"""Tests of the pure math of the ice time forecast (#55)."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import Phase, given, settings
from hypothesis import strategies as st
from toi_support import skater_game

from hockey_model.game_model.seasons import season_code
from hockey_model.player_model.toi_state import (
    EMPTY,
    NO_HISTORY,
    STRENGTHS,
    Decayed,
    Series,
    Settings,
    add,
    advance,
    band_of,
    fit_league,
    history_start,
    predict,
    scale_team,
    shrink,
    spreads_of,
    to_total,
    training_seasons,
)

FLAT = dict.fromkeys(Series, Settings(half_life=1.0, prior=0.0))
# No shrinking: a failing mutant must stop the run quickly (see the mutation gate).
NO_SHRINK = settings(phases=(Phase.generate,))
TRAINED = (20232024, 20242025)


def _both_seasons(*rows) -> list:
    """Copy each row into both training seasons of 20252026, with a game id of its own."""
    return [replace(row, season=s, game_id=row.game_id + s) for row in rows for s in TRAINED]


def test_a_half_life_of_one_game_halves_each_older_game() -> None:
    state = add(add(EMPTY, 600.0, 1.0), 900.0, 1.0)

    assert state == Decayed(total=1200.0, weight=1.5, games=2)
    assert shrink(state, mean=0.0, prior=0.0) == pytest.approx(800.0)


def test_a_player_with_no_game_gets_the_position_mean() -> None:
    assert shrink(EMPTY, mean=777.0, prior=2.0) == 777.0
    assert shrink(EMPTY, mean=777.0, prior=0.0) == 777.0


def test_the_prior_weighs_as_that_many_games() -> None:
    state = add(EMPTY, 1200.0, 5.0)

    assert shrink(state, mean=600.0, prior=1.0) == pytest.approx(900.0)


def test_a_promotion_moves_the_forecast_at_the_rate_of_the_half_life() -> None:
    state = EMPTY
    for _ in range(40):
        state = add(state, 720.0, 5.0)
    for _ in range(5):
        state = add(state, 1080.0, 5.0)

    forecast = shrink(state, mean=900.0, prior=0.0)

    # After one half-life of games the forecast has covered half of the change.
    assert forecast == pytest.approx(900.0, abs=3.0)


@pytest.mark.parametrize(
    ("games", "band"), [(0, 0), (1, 1), (4, 1), (5, 2), (19, 2), (20, 3), (500, 3)]
)
def test_the_band_follows_the_count_of_earlier_games(games: int, band: int) -> None:
    assert band_of(games) == band


def test_the_strength_states_sum_to_the_total() -> None:
    scaled = to_total({Series.EV: 600.0, Series.PP: 100.0, Series.SH: 100.0}, 1000.0)

    assert scaled == {Series.EV: 750.0, Series.PP: 125.0, Series.SH: 125.0}


def test_states_with_no_time_take_the_total_as_even_strength() -> None:
    scaled = to_total({Series.EV: 0.0, Series.PP: 0.0, Series.SH: 0.0}, 900.0)

    assert scaled == {Series.EV: 900.0, Series.PP: 0.0, Series.SH: 0.0}


def test_no_power_play_time_over_many_games_gives_a_forecast_near_zero() -> None:
    rows = [skater_game(i, seconds=900, split=(900, 0, 0)) for i in range(60)]
    rows += [skater_game(i, player=2, seconds=900, split=(600, 300, 0)) for i in range(60)]
    rows = _both_seasons(*rows)
    settings = dict.fromkeys(Series, Settings(half_life=8.0, prior=0.5))
    league = fit_league(rows, 20252026, settings)

    history = NO_HISTORY
    for game in rows[:60]:
        history = advance(history, game, settings)
    means = predict(history, "F", league.means, settings)

    assert means[Series.PP] < 0.05 * league.means[(Series.PP, "F")]


def test_the_league_means_read_the_two_training_seasons_only() -> None:
    old = skater_game(0, season=20222023, seconds=100)
    train = [
        skater_game(1, season=20232024, seconds=600),
        skater_game(2, season=20242025, seconds=800),
    ]
    now = skater_game(3, season=20252026, seconds=3000)

    league = fit_league([old, *train, now], 20252026, FLAT)

    assert league.means[(Series.ALL, "F")] == pytest.approx(700.0)


def test_the_team_target_is_the_mean_summed_time_of_a_team_game() -> None:
    rows = _both_seasons(
        *[
            skater_game(game, player=player, seconds=1000, split=(800, 150, 50))
            for game in (1, 2)
            for player in (1, 2, 3)
        ]
    )

    league = fit_league(rows, 20252026, FLAT)

    assert league.targets == {
        Series.ALL: 3000.0,
        Series.EV: 2400.0,
        Series.PP: 450.0,
        Series.SH: 150.0,
    }


def test_even_strength_takes_the_time_that_games_with_no_split_add() -> None:
    # A game with no usable stints is often a long one, such as an overtime game.
    rows = _both_seasons(
        skater_game(1, seconds=1000, split=(800, 150, 50)), skater_game(2, seconds=1200)
    )

    league = fit_league(rows, 20252026, FLAT)

    assert league.targets == {
        Series.ALL: 1100.0,
        Series.EV: 900.0,
        Series.PP: 150.0,
        Series.SH: 50.0,
    }


def test_a_store_with_no_strength_split_has_a_total_target_only() -> None:
    league = fit_league(_both_seasons(skater_game(1, seconds=1000)), 20252026, FLAT)

    assert league.targets == {Series.ALL: 1000.0}


def test_a_fit_with_no_training_game_names_the_fix() -> None:
    with pytest.raises(ValueError, match="no skater game in the seasons 20232024 and 20242025"):
        fit_league([skater_game(1, season=20252026, seconds=900)], 20252026, FLAT)


def test_the_league_names_the_training_seasons_that_it_read() -> None:
    league = fit_league([skater_game(1, season=20242025, seconds=900)], 20252026, FLAT)

    assert league.seasons == (20242025,)


def test_the_spread_is_the_root_mean_square_of_the_residuals() -> None:
    # One player who alternates 600 and 900: with a one-game memory each residual is large.
    rows = [
        skater_game(80 * index + day, season=season, seconds=600 if day % 2 else 900)
        for index, season in enumerate(TRAINED)
        for day in range(80)
    ]
    settings = dict.fromkeys(Series, Settings(half_life=1e-9, prior=0.0))

    league = fit_league(rows, 20252026, settings)

    assert league.spread(Series.ALL, "F", 40) == pytest.approx(300.0, abs=1.0)


def test_a_group_with_few_residuals_takes_the_spread_of_its_position_group() -> None:
    rows = _both_seasons(*[skater_game(i, seconds=600 if i % 2 else 900) for i in range(80)])
    league = fit_league(rows, 20252026, FLAT)

    everything = league.spread(Series.ALL, "F", 40)

    assert league.spread(Series.ALL, "F", 1) == pytest.approx(
        league.spreads[(Series.ALL, "F", None)]
    )
    assert everything > 0.0


def test_a_position_group_with_no_residual_names_the_group() -> None:
    league = fit_league(_both_seasons(skater_game(1, seconds=900)), 20252026, FLAT)

    with pytest.raises(ValueError, match="position group 'D'"):
        league.spread(Series.ALL, "D", 3)


def _means(total: float, pp: float) -> dict[Series, float]:
    return {Series.ALL: total, Series.EV: total - pp, Series.PP: pp, Series.SH: 0.0}


def test_the_scaled_roster_sums_to_each_target() -> None:
    targets = {Series.ALL: 4000.0, Series.EV: 3000.0, Series.PP: 800.0, Series.SH: 200.0}
    roster = [
        {Series.ALL: 1000.0, Series.EV: 700.0, Series.PP: 200.0, Series.SH: 100.0},
        {Series.ALL: 600.0, Series.EV: 500.0, Series.PP: 0.0, Series.SH: 100.0},
    ]

    scaled = scale_team(roster, targets)

    for series, target in targets.items():
        assert sum(player[series] for player in scaled) == pytest.approx(target)
    assert scaled[1][Series.PP] == 0.0


def test_a_roster_with_no_split_target_scales_the_total() -> None:
    scaled = scale_team([_means(1000.0, 0.0), _means(500.0, 0.0)], {Series.ALL: 3000.0})

    assert [player[Series.ALL] for player in scaled] == [2000.0, 1000.0]


@given(
    st.lists(st.tuples(*[st.floats(min_value=0.0, max_value=3000.0)] * 3), min_size=1, max_size=19)
)
def test_scaling_conserves_the_targets_and_stays_finite(
    players: list[tuple[float, float, float]],
) -> None:
    roster = [
        {Series.ALL: sum(p), Series.EV: p[0], Series.PP: p[1], Series.SH: p[2]} for p in players
    ]
    targets = {Series.ALL: 18000.0, Series.EV: 15000.0, Series.PP: 1500.0, Series.SH: 1500.0}

    scaled = scale_team(roster, targets)

    for series, target in targets.items():
        values = [player[series] for player in scaled]
        assert all(math.isfinite(v) and v >= 0.0 for v in values)
        assert sum(values) == pytest.approx(target)


def test_the_skater_game_helper_orders_games_by_start() -> None:
    first, second = skater_game(1), skater_game(2)

    assert second.start - first.start == timedelta(days=1)
    assert first.start.tzinfo is UTC
    assert isinstance(first.start, datetime)


@given(
    st.floats(min_value=0.0, max_value=3000.0),
    st.floats(min_value=0.0, max_value=3000.0),
    st.floats(min_value=0.0, max_value=3000.0),
    st.floats(min_value=0.0, max_value=10000.0),
)
@NO_SHRINK
def test_the_strength_states_keep_their_ratios_and_meet_the_total(
    ev: float, pp: float, sh: float, total: float
) -> None:
    scaled = to_total({Series.EV: ev, Series.PP: pp, Series.SH: sh}, total)

    assert set(scaled) == set(STRENGTHS)
    assert all(math.isfinite(value) and value >= 0.0 for value in scaled.values())
    assert sum(scaled.values()) == pytest.approx(total, abs=1e-6 * max(total, 1.0))


@given(
    st.floats(min_value=1.0, max_value=3000.0),
    st.floats(min_value=1.0, max_value=3000.0),
    st.floats(min_value=1.0, max_value=3000.0),
    st.floats(min_value=1000.0, max_value=10000.0),
)
@NO_SHRINK
def test_the_strength_states_keep_their_ratios(
    ev: float, pp: float, sh: float, total: float
) -> None:
    scaled = to_total({Series.EV: ev, Series.PP: pp, Series.SH: sh}, total)

    # The game is in seconds, never near a denormal, where a scaled value holds too few
    # bits for a ratio to mean anything.
    assert scaled[Series.EV] / scaled[Series.SH] == pytest.approx(ev / sh)


@given(st.integers(min_value=1900, max_value=2100))
@NO_SHRINK
def test_the_training_seasons_come_before_the_season(start_year: int) -> None:
    season = season_code(start_year)

    found = training_seasons(season)

    assert found == (season_code(start_year - 2), season_code(start_year - 1))
    assert history_start(season) == season_code(start_year - 3)


@given(
    st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=4000.0), st.floats(min_value=0.0, max_value=4000.0)
        ),
        min_size=1,
        max_size=30,
    )
)
@NO_SHRINK
def test_the_whole_group_spread_pools_every_residual(pairs: list[tuple[float, float]]) -> None:
    squares = {
        (Series.ALL, "F", 0): [s for s, _ in pairs],
        (Series.ALL, "F", 2): [s for _, s in pairs],
    }

    found = spreads_of(squares)

    pooled = math.fsum(s for pair in pairs for s in pair) / (2 * len(pairs))
    assert found[(Series.ALL, "F", None)] == pytest.approx(math.sqrt(pooled))
    assert all(value >= 0.0 for value in found.values())
