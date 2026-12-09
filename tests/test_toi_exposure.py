"""Tests of the ice time forecast that reads the store (#55)."""

import sqlite3
from collections import defaultdict
from datetime import datetime

import pytest
from events_support import reconciled_game
from research_support import assert_future_invariant
from seeding import add_game, utc
from toi_support import skater_game

from hockey_model.player_model.exposure import (
    ToiForecast,
    ToiModel,
    expected_toi,
    fit_toi_model,
)
from hockey_model.player_model.toi_state import (
    NO_HISTORY,
    SETTINGS,
    STRENGTHS,
    Series,
    advance,
    fit_league,
)
from hockey_model.sources.nhl import BoxscoreRows, PlayerRow, SkaterRow
from hockey_model.store.nhl_writes import write_boxscore
from hockey_model.types import MissingProjectionError

CUTOFF = utc("2026-01-01T00:00")
FORWARDS = tuple(range(1, 13))
DEFENCE = tuple(range(13, 19))
ROSTER = (*FORWARDS, *DEFENCE)
GOALIE = 99


def _seconds(player: int) -> int:
    return 800 + 20 * player if player in FORWARDS else 1200 + 10 * player


def _game(
    store: sqlite3.Connection,
    game_id: int,
    start: str,
    season: int,
    seconds: dict[int, int] | None = None,
) -> None:
    add_game(store, game_id, start, season=season)
    played = seconds or {player: _seconds(player) for player in ROSTER}
    players = [PlayerRow(p, f"Skater {p}", "C" if p in FORWARDS else "D", "TOR") for p in ROSTER]
    players.append(PlayerRow(GOALIE, "A Goalie", "G", "TOR"))
    skaters = [SkaterRow("TOR", p, value, 0, 0) for p, value in played.items()]
    write_boxscore(
        store,
        game_id,
        BoxscoreRows(game_id, "TOR", "BOS", players, skaters, []),
        utc("2026-11-01T00:00"),
    )


@pytest.fixture
def seasons(store: sqlite3.Connection) -> sqlite3.Connection:
    """Two training seasons and a few games of the season of the cutoff."""
    for year, season in ((2022, 20222023), (2023, 20232024), (2024, 20242025), (2025, 20252026)):
        for day in range(1, 21):
            _game(store, year * 1_000_000 + 20_000 + day, f"{year}-10-{day:02d}T23:00", season)
    return store


def test_a_steady_player_keeps_the_same_ice_time(seasons: sqlite3.Connection) -> None:
    found = expected_toi(seasons, 3, CUTOFF)

    assert found.mean == pytest.approx(_seconds(3), abs=20.0)
    assert found.games == 80
    assert found.sd >= 0.0
    assert found.by_strength is None


def test_a_promotion_moves_the_forecast(seasons: sqlite3.Connection) -> None:
    for day in range(21, 26):
        played = {player: _seconds(player) for player in ROSTER} | {1: 1100}
        _game(seasons, 2025020000 + day, f"2025-10-{day}T23:00", 20252026, played)

    found = expected_toi(seasons, 1, CUTOFF)

    # Five games at half-life three cover about two thirds of the change.
    assert 960 < found.mean < 1100


def test_a_player_with_no_game_gets_the_position_mean(seasons: sqlite3.Connection) -> None:
    add_game(seasons, 2025029999, "2025-12-01T23:00")
    write_boxscore(
        seasons,
        2025029999,
        BoxscoreRows(2025029999, "TOR", "BOS", [PlayerRow(500, "A Rookie", "D", "TOR")], [], []),
        utc("2026-11-01T00:00"),
    )

    found = expected_toi(seasons, 500, CUTOFF)

    assert found.mean == pytest.approx(sum(map(_seconds, DEFENCE)) / len(DEFENCE))
    assert found.games == 0


def test_a_goalie_has_no_ice_time_forecast(seasons: sqlite3.Connection) -> None:
    with pytest.raises(MissingProjectionError, match="player 99 is a goalie"):
        expected_toi(seasons, GOALIE, CUTOFF)


def test_an_unknown_player_names_the_fix(seasons: sqlite3.Connection) -> None:
    with pytest.raises(MissingProjectionError, match="no stored player 12345.*refresh"):
        expected_toi(seasons, 12345, CUTOFF)


def test_a_cutoff_between_seasons_takes_the_season_of_the_new_games(
    seasons: sqlite3.Connection,
) -> None:
    # A September cutoff belongs to the season that starts that month, and the 2019-20 games
    # that ran into September 2020 are the exception that a caller can name.
    september = fit_toi_model(seasons, utc("2025-09-15T00:00"))
    named = fit_toi_model(seasons, utc("2025-09-15T00:00"), season=20242025)

    assert september.league.means == fit_toi_model(seasons, utc("2025-10-15T00:00")).league.means
    assert named.league.means == fit_toi_model(seasons, utc("2024-11-15T00:00")).league.means


def test_a_naive_cutoff_is_refused(seasons: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="time zone"):
        expected_toi(seasons, 1, datetime(2026, 1, 1))


def test_the_roster_sums_to_the_team_target(seasons: sqlite3.Connection) -> None:
    model = fit_toi_model(seasons, CUTOFF)

    found = model.team_forecast(ROSTER)

    assert set(found) == set(ROSTER)
    assert sum(f.mean for f in found.values()) == pytest.approx(sum(map(_seconds, ROSTER)))


def test_an_unnamed_skater_takes_the_mean_skater(seasons: sqlite3.Connection) -> None:
    model = fit_toi_model(seasons, CUTOFF)

    found = model.team_forecast((*ROSTER[:-1], None))

    assert set(found) == set(ROSTER[:-1])
    total = sum(map(_seconds, ROSTER))
    assert sum(f.mean for f in found.values()) < total
    assert sum(f.mean for f in found.values()) == pytest.approx(total, rel=0.08)


def test_a_short_bench_shares_the_whole_team_time(seasons: sqlite3.Connection) -> None:
    model = fit_toi_model(seasons, CUTOFF)

    found = model.team_forecast(ROSTER[:15])

    assert sum(f.mean for f in found.values()) == pytest.approx(sum(map(_seconds, ROSTER)))


@pytest.mark.parametrize(
    ("roster", "message"),
    [
        (ROSTER[:14], "14 skaters"),
        ((*ROSTER, 100, 101), "20 skaters"),
        ((*ROSTER[:-1], ROSTER[0]), "player 1 is named twice"),
    ],
)
def test_a_roster_that_cannot_dress_is_refused(
    seasons: sqlite3.Connection, roster: tuple[int, ...], message: str
) -> None:
    model = fit_toi_model(seasons, CUTOFF)

    with pytest.raises(ValueError, match=message):
        model.team_forecast(roster)


def test_the_single_call_with_a_roster_scales_over_it(seasons: sqlite3.Connection) -> None:
    model = fit_toi_model(seasons, CUTOFF)

    assert expected_toi(seasons, 3, CUTOFF, roster=ROSTER) == model.team_forecast(ROSTER)[3]
    with pytest.raises(ValueError, match="player 3 is not in the roster"):
        expected_toi(seasons, 3, CUTOFF, roster=(*ROSTER[:2], *ROSTER[3:]))


def _synthetic_model(players: int = 18) -> ToiModel:
    """Return a model over the stored rows of no store, with the strength states present."""
    games = [
        skater_game(
            day,
            player=player,
            seconds=600 + 20 * player,
            split=(500 + 20 * player, 60, 40),
            group="F" if player <= 12 else "D",
        )
        for day in range(30)
        for player in range(1, players + 1)
    ]
    league = fit_league(games, 20252026, SETTINGS)
    histories: dict = defaultdict(lambda: NO_HISTORY)
    for game in games:
        histories[game.nhl_id] = advance(histories[game.nhl_id], game, SETTINGS)
    groups = {player: ("F" if player <= 12 else "D") for player in range(1, players + 1)}
    return ToiModel(league, dict(histories), groups)


def test_a_missing_training_season_stops_the_fit(store: sqlite3.Connection) -> None:
    reconciled_game(store)

    with pytest.raises(ValueError, match="no skater game in season 20242025"):
        fit_toi_model(store, utc("2026-10-01T00:00"))


def test_the_strength_states_sum_to_the_total() -> None:
    model = _synthetic_model()
    player = next(
        nhl_id for nhl_id, history in model.histories.items() if history[Series.PP].total > 0
    )

    found = model.forecast(player)

    assert found.by_strength is not None
    assert set(found.by_strength) == set(STRENGTHS)
    assert sum(d.mean for d in found.by_strength.values()) == pytest.approx(found.mean)


def test_the_roster_sums_to_each_strength_target() -> None:
    model = _synthetic_model()
    team = list(ROSTER)

    found = model.team_forecast(team)

    for series in STRENGTHS:
        total = sum(f.by_strength[series].mean for f in found.values() if f.by_strength)
        assert total == pytest.approx(model.league.targets[series])
    assert sum(f.mean for f in found.values()) == pytest.approx(
        sum(model.league.targets[series] for series in STRENGTHS)
    )


def test_later_games_do_not_change_a_forecast(seasons: sqlite3.Connection) -> None:
    def build(conn: sqlite3.Connection) -> ToiForecast:
        return expected_toi(conn, 3, CUTOFF, roster=ROSTER)

    def later(conn: sqlite3.Connection) -> None:
        for day in range(1, 11):
            played = {player: 100 + player for player in ROSTER}
            _game(conn, 2025021000 + day, f"2026-01-{day:02d}T23:00", 20252026, played)

    assert_future_invariant(build, seasons, later)
