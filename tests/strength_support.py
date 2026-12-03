"""Hand-made strength games for the tests of the strength rates (#41)."""

from datetime import UTC, datetime, timedelta

from hockey_model.game_model.strength_classes import StrengthClass, TeamTotals, mirror
from hockey_model.game_model.strength_rates import StrengthGame

FIRST = datetime(2020, 10, 1, 23, tzinfo=UTC)
SEASON = 20202021

# One team side of an ordinary game: seconds and goals by class.
SIDE = {StrengthClass.EV5: (3000, 2), StrengthClass.PP1: (300, 1), StrengthClass.PK1: (300, 0)}


def sides(
    home: dict[StrengthClass, tuple[int, int]], away_goals: dict[StrengthClass, int]
) -> tuple[TeamTotals, TeamTotals]:
    """Return both totals. The away seconds mirror the home seconds."""
    home_totals = TeamTotals(
        {c: s for c, (s, _) in home.items()}, {c: g for c, (_, g) in home.items() if g}
    )
    away_totals = TeamTotals(
        {mirror(c): s for c, (s, _) in home.items()},
        {c: g for c, g in away_goals.items() if g},
    )
    return home_totals, away_totals


def strength_game(
    day: int,
    home: str = "EDM",
    away: str = "LAK",
    *,
    home_side: dict[StrengthClass, tuple[int, int]] | None = None,
    away_goals: dict[StrengthClass, int] | None = None,
    season: int = SEASON,
) -> StrengthGame:
    """Return the game of ``day`` days after the first one."""
    totals = sides(
        SIDE if home_side is None else home_side,
        {StrengthClass.EV5: 2, StrengthClass.PP1: 1} if away_goals is None else away_goals,
    )
    return StrengthGame(day + 1, season, FIRST + timedelta(days=day), home, away, *totals)
