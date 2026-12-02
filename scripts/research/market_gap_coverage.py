"""Check the inputs of the #78 joint test, and count the values that had no history."""

import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime

from market_gap_data import GoalieGame, TeamGame
from market_gap_tune import RoundPlan

from hockey_model.game_model.seasons import season_code
from hockey_model.game_model.training import TrainingRow
from hockey_model.sources.nhl import GameRow
from hockey_model.sources.teams import franchise
from hockey_model.store.reads import RESULT_DELAY


def _planned_seasons(plan: RoundPlan) -> set[int]:
    spans = (plan.tune, plan.scored)
    seasons = {
        season_code(year)
        for first, last in spans
        for year in range(first // 10000, last // 10000 + 1)
    }
    return seasons.union(*(window for _, window in plan.windows))


def check_inputs(rows: Sequence[TrainingRow], teams: Sequence[TeamGame], plan: RoundPlan) -> None:
    """Refuse a store that would shrink a season or a game out of the test without an error."""
    present = {r.game.season for r in rows}
    for season in sorted(_planned_seasons(plan)):
        if season not in present:
            raise ValueError(
                f"check inputs: season {season} has no games; refresh with a longer backfill"
            )
    per_game = Counter(t.game_id for t in teams)
    for row in rows:
        game = row.game
        in_range = plan.fit_first <= game.season <= plan.scored[1]
        if in_range and per_game[game.game_id] != 2:  # noqa: PLR2004  # a game has two teams
            raise ValueError(
                f"check inputs: game {game.game_id} has {per_game[game.game_id]} MoneyPuck "
                "team rows, not 2; refresh the MoneyPuck rows"
            )


def _first_starts(pairs: Sequence[tuple[object, datetime]]) -> dict[object, datetime]:
    first: dict[object, datetime] = {}
    for key, start in pairs:
        first[key] = min(start, first.get(key, start))
    return first


def input_coverage(
    run: str,
    games: Sequence[GameRow],
    teams: Sequence[TeamGame],
    goalies: Sequence[GoalieGame],
    starters: Mapping[int, tuple[int | None, int | None]],
) -> list[dict]:
    """Return, for each season, how many sides and starters of ``games`` had no history."""
    team_first = _first_starts([(t.team, t.start) for t in teams])
    goalie_first = _first_starts([(g.nhl_id, g.start) for g in goalies])

    def unseen(first: dict, key: object, game: GameRow) -> bool:
        return key not in first or first[key] > game.start - RESULT_DELAY

    counts: dict[int, Counter] = {}
    for game in games:
        count = counts.setdefault(game.season, Counter())
        count["games"] += 1
        for team in (game.home, game.away):
            count["team_sides_without_history"] += unseen(team_first, franchise(team), game)
        for nhl_id in starters[game.game_id]:
            if nhl_id is None:
                count["starters_missing"] += 1
            else:
                count["starters_without_history"] += unseen(goalie_first, nhl_id, game)
    names = ("games", "team_sides_without_history", "starters_missing", "starters_without_history")
    return [
        {"run": run, "season": season, **{name: counts[season][name] for name in names}}
        for season in sorted(counts)
    ]


def goalie_row_gaps(conn: sqlite3.Connection, first: int, last: int) -> list[dict]:
    """Return the final games of each game type, and those with no MoneyPuck goalie row."""
    cursor = conn.execute(
        "SELECT g.game_type, COUNT(1), SUM(NOT EXISTS (SELECT 1 FROM latest_mp_goalie_games m"
        " WHERE m.game_id = g.game_id)) FROM latest_final_games g"
        " WHERE g.season BETWEEN ? AND ? GROUP BY g.game_type ORDER BY g.game_type",
        (first, last),
    )
    return [
        {"game_type": kind, "final_games": total, "games_without_goalie_rows": without}
        for kind, total, without in cursor
    ]
