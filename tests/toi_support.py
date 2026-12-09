"""Shared helpers for the tests of the ice time forecast (#55)."""

from datetime import UTC, datetime, timedelta

from hockey_model.player_model.toi_state import SkaterGame

FIRST_START = datetime(2024, 10, 1, 23, tzinfo=UTC)


def skater_game(
    day: int,
    *,
    player: int = 1,
    season: int = 20242025,
    seconds: int = 900,
    split: tuple[int, int, int] | None = None,
    team: str = "TOR",
    group: str = "F",
) -> SkaterGame:
    """Return one skater game that starts ``day`` days into its season."""
    start = FIRST_START.replace(year=season // 10000) + timedelta(days=day)
    return SkaterGame(season * 1000 + day, season, start, team, player, group, seconds, split)
