"""Tests for the shrunk strength rates, the matched forecast, and its fallback (#41)."""

from datetime import timedelta

import pytest
from strength_support import FIRST, strength_game

from hockey_model.game_model.strength_classes import StrengthClass
from hockey_model.game_model.strength_rates import (
    MIN_TEAM_GAMES,
    Settings,
    StrengthHistory,
    StrengthModel,
    TeamSums,
    collapse,
    league_baseline,
    matched_goals,
    strength_forecast,
    team_rates,
)

SETTINGS = Settings(window=82, k_ev=2900.0, k_st=300.0)
LATER = FIRST + timedelta(days=400)
C = StrengthClass


def _league(games=None):
    league = league_baseline([strength_game(d) for d in range(4)] if games is None else games)
    assert league is not None
    return league


def test_the_league_baseline_holds_rates_per_second_and_seconds_per_team_game() -> None:
    league = _league([strength_game(0)])

    # Both teams: 6000 ev5 seconds and 4 goals, and 600 pp1 seconds and 2 goals.
    assert league.rates[C.EV5] == pytest.approx(4 / 6000)
    assert league.rates[C.PP1] == pytest.approx(2 / 600)
    assert league.rates[C.PK1] == 0.0
    assert league.seconds == {C.EV5: 3000.0, C.PP1: 300.0, C.PK1: 300.0}


def test_the_class_times_add_to_the_mean_game_length() -> None:
    short = strength_game(0, home_side={C.EV5: (3600, 1)})
    long = strength_game(1, home_side={C.EV5: (3600, 1), C.EV3: (300, 0)})

    league = _league([short, long])

    assert sum(league.seconds.values()) == pytest.approx((3600 + 3900) / 2)


def test_no_game_gives_no_league_baseline() -> None:
    assert league_baseline([]) is None


def test_the_history_sums_one_side_of_each_game_with_its_own_exposure() -> None:
    history = StrengthHistory([strength_game(0), strength_game(1, "LAK", "EDM")])

    sums = history.sums("EDM", LATER, window=82)

    # Home in game 1: 2 ev goals, 1 pp goal. Away in game 2: 2 ev goals, 1 pp goal.
    assert sums == TeamSums(
        games=2, ev_gf=4, ev_ga=4, ev_sec=6000, pp_gf=2, pp_sec=600, pk_ga=2, pk_sec=600
    )


def test_the_history_keeps_the_newest_games_of_the_window() -> None:
    games = [strength_game(d, home_side={C.EV5: (100 * (d + 1), 0)}) for d in range(5)]

    sums = StrengthHistory(games).sums("EDM", LATER, window=2)

    assert (sums.games, sums.ev_sec) == (2, 400 + 500)


def test_a_game_that_was_not_over_at_the_cutoff_is_not_in_the_history() -> None:
    history = StrengthHistory([strength_game(0), strength_game(1)])
    second_start = FIRST + timedelta(days=1)

    assert history.sums("EDM", second_start, window=82).games == 1
    assert history.sums("EDM", second_start + timedelta(hours=2), window=82).games == 1
    assert history.sums("EDM", second_start + timedelta(hours=3), window=82).games == 2


def test_a_franchise_keeps_its_history_over_a_new_code() -> None:
    history = StrengthHistory([strength_game(0, "ARI", "LAK")])

    assert history.sums("UTA", LATER, window=82).games == 1


def test_a_shrunk_rate_adds_the_prior_seconds_at_the_league_rate() -> None:
    league = _league()
    sums = TeamSums(1, ev_gf=3, ev_ga=1, ev_sec=2900, pp_gf=1, pp_sec=300, pk_ga=0, pk_sec=300)

    rates = team_rates(sums, league, SETTINGS)

    ev, pp = league.rates[C.EV5], league.rates[C.PP1]
    assert rates.ev_off == pytest.approx((3 + 2900 * ev) / 5800)
    assert rates.ev_def == pytest.approx((1 + 2900 * ev) / 5800)
    assert rates.pp_off == pytest.approx((1 + 300 * pp) / 600)
    assert rates.pk_def == pytest.approx((0 + 300 * pp) / 600)


def test_more_power_play_time_with_the_same_goals_and_game_length_lowers_the_rate() -> None:
    def pp_off(pp_seconds: int) -> float:
        side = {C.EV5: (3600 - pp_seconds, 2), C.PP1: (pp_seconds, 1)}
        sums = StrengthHistory([strength_game(0, home_side=side)]).sums("EDM", LATER, 82)
        return team_rates(sums, _league(), SETTINGS).pp_off

    assert pp_off(600) < pp_off(300)


def test_the_penalty_kill_rate_uses_the_penalty_kill_seconds() -> None:
    def pk_def(pk_seconds: int) -> float:
        side = {C.EV5: (3600 - pk_seconds, 0), C.PK1: (pk_seconds, 0)}
        game = strength_game(0, home_side=side, away_goals={C.PP1: 1})
        sums = StrengthHistory([game]).sums("EDM", LATER, 82)
        return team_rates(sums, _league(), SETTINGS).pk_def

    assert pk_def(600) < pk_def(300)


def test_a_team_with_no_power_play_time_has_the_league_rate() -> None:
    league = _league()
    sums = TeamSums(1, ev_gf=1, ev_ga=1, ev_sec=3600, pp_gf=0, pp_sec=0, pk_ga=0, pk_sec=0)

    rates = team_rates(sums, league, SETTINGS)

    assert rates.pp_off == pytest.approx(league.rates[C.PP1])
    assert rates.pk_def == pytest.approx(league.rates[C.PP1])


def test_the_forecast_matches_a_power_play_with_the_other_penalty_kill() -> None:
    league = _league()
    ev, pp = league.rates[C.EV5], league.rates[C.PP1]
    average = TeamSums(1, 0, 0, 0, 0, 0, 0, 0)
    base = team_rates(average, league, SETTINGS)
    leaky = team_rates(TeamSums(1, 0, 0, 0, 0, 0, pk_ga=9, pk_sec=300), league, SETTINGS)

    home, away = matched_goals(base, leaky, league)

    assert home == pytest.approx(3000 * ev + 300 * leaky.pk_def)
    assert away == pytest.approx(3000 * ev + 300 * pp)


def test_a_swap_of_home_and_away_swaps_the_forecast() -> None:
    league = _league()
    first = team_rates(TeamSums(1, 5, 1, 2900, 2, 300, 0, 300), league, SETTINGS)
    second = team_rates(TeamSums(1, 1, 4, 2900, 0, 300, 3, 300), league, SETTINGS)

    assert matched_goals(first, second, league) == matched_goals(second, first, league)[::-1]


def test_the_rare_classes_enter_at_the_league_rate() -> None:
    side = {C.EV5: (3000, 2), C.EN_FOR: (60, 1), C.EN_AGAINST: (60, 2)}
    league = _league([strength_game(0, home_side=side, away_goals={C.EN_AGAINST: 1})])
    base = team_rates(TeamSums(1, 0, 0, 0, 0, 0, 0, 0), league, SETTINGS)

    home, _ = matched_goals(base, base, league)

    rare = sum(league.seconds[c] * league.rates[c] for c in (C.EN_FOR, C.EN_AGAINST))
    assert home == pytest.approx(3000 * league.rates[C.EV5] + rare)


def _forecast(history_games: int, league=None, aggregate=(2.5, 3.5)):
    history = StrengthHistory([strength_game(d) for d in range(history_games)])
    model = StrengthModel(history, _league() if league is None else league, SETTINGS)
    return strength_forecast(model, ("EDM", "LAK"), LATER, lambda: aggregate)


def test_a_team_with_enough_games_gets_the_strength_forecast() -> None:
    found = _forecast(MIN_TEAM_GAMES)

    assert found.fallback is None
    assert found.home_goals == pytest.approx(found.away_goals)


def test_a_team_with_too_few_games_takes_the_aggregate_rates_with_a_note() -> None:
    found = _forecast(MIN_TEAM_GAMES - 1)

    assert (found.home_goals, found.away_goals) == (2.5, 3.5)
    assert found.fallback == f"EDM, LAK: fewer than {MIN_TEAM_GAMES} reconciled games"


def test_no_league_baseline_takes_the_aggregate_rates_with_a_note() -> None:
    model = StrengthModel(StrengthHistory([]), None, SETTINGS)

    found = strength_forecast(model, ("EDM", "LAK"), LATER, lambda: (2.0, 3.0))

    assert (found.home_goals, found.away_goals) == (2.0, 3.0)
    assert found.fallback == "no reconciled game in the training seasons"


def test_the_log_ratio_floors_a_rate_of_zero() -> None:
    found = _forecast(0, aggregate=(0.0, 1.0))

    assert found.log_ratio == pytest.approx(-2.302585092994046)


def test_a_later_game_does_not_change_an_earlier_forecast() -> None:
    games = [strength_game(d) for d in range(MIN_TEAM_GAMES)]
    cutoff = FIRST + timedelta(days=MIN_TEAM_GAMES)
    future = strength_game(MIN_TEAM_GAMES + 1, home_side={C.EV5: (3600, 9)})

    def build(rows):
        model = StrengthModel(StrengthHistory(rows), _league(), SETTINGS)
        return strength_forecast(model, ("EDM", "LAK"), cutoff, lambda: (1.0, 1.0))

    assert build(games) == build([*games, future])


def test_collapse_puts_all_play_in_one_class_with_the_same_totals() -> None:
    collapsed = collapse(strength_game(0))

    assert collapsed.home_totals.seconds == {C.EV5: 3600}
    assert collapsed.home_totals.goals == {C.EV5: 3}
    assert collapsed.away_totals.goals == {C.EV5: 3}
