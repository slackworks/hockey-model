"""Refuse a strict export when the store cannot show what it held at ``as_of`` (#36)."""

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from hockey_model.sources.nhl import GameRow
from hockey_model.store.fits import FitArtifact
from hockey_model.store.source_reads import LIVE_FEED_MAX_AGE, MONEYPUCK_MAX_AGE
from hockey_model.store.timestamps import iso_utc
from hockey_model.types import HockeyModelError

# Each query returns a game that was over long before ``as_of`` with a row that the store first
# read after ``as_of``. A backfill gives this case, for one team or goalie of a game too.
_BACKFILLS = {
    "final result": (
        "SELECT game_id FROM games WHERE state IN ('FINAL', 'OFF') GROUP BY game_id"
        " HAVING MIN(fetched_at) > :as_of AND MIN(start_utc) <= :results ORDER BY game_id LIMIT 1"
    ),
    "goalie line": (
        "SELECT w.game_id FROM goalie_games w JOIN games g ON g.game_id = w.game_id"
        " GROUP BY w.game_id, w.nhl_id"
        " HAVING MIN(w.fetched_at) > :as_of AND MIN(g.start_utc) <= :results"
        " ORDER BY w.game_id LIMIT 1"
    ),
    "MoneyPuck team row": (
        "SELECT m.game_id FROM mp_team_games m JOIN games g ON g.game_id = m.game_id"
        " GROUP BY m.game_id, m.team"
        " HAVING MIN(m.fetched_at) > :as_of AND MIN(g.start_utc) <= :moneypuck"
        " ORDER BY m.game_id LIMIT 1"
    ),
    "MoneyPuck goalie row": (
        "SELECT m.game_id FROM mp_goalie_games m JOIN games g ON g.game_id = m.game_id"
        " GROUP BY m.game_id, m.nhl_id"
        " HAVING MIN(m.fetched_at) > :as_of AND MIN(g.start_utc) <= :moneypuck"
        " ORDER BY m.game_id LIMIT 1"
    ),
}
_FIX = "use --mode restatement, which says that it uses the rows of now"


def _check_games(conn: sqlite3.Connection, games: Sequence[GameRow], as_of: datetime) -> None:
    for game in games:
        (first,) = conn.execute(
            "SELECT MIN(fetched_at) FROM games WHERE game_id = ?", (game.game_id,)
        ).fetchone()
        if first > iso_utc(as_of):
            raise HockeyModelError(
                f"strict export: game {game.game_id} was first read after as_of; {_FIX}"
            )


def check_strict_evidence(
    conn: sqlite3.Connection, artifact: FitArtifact, games: Sequence[GameRow], as_of: datetime
) -> None:
    """Raise ``HockeyModelError`` when the fit or a row that it needs came after ``as_of``."""
    if artifact.created_at > as_of:
        raise HockeyModelError(
            f"strict export: fit {artifact.fit_id} was saved after as_of; "
            "pass --fit-id with a fit that was saved before it"
        )
    _check_games(conn, games, as_of)
    values = {
        "as_of": iso_utc(as_of),
        "results": iso_utc(as_of - LIVE_FEED_MAX_AGE),
        "moneypuck": iso_utc(as_of - MONEYPUCK_MAX_AGE),
    }
    for what, query in _BACKFILLS.items():
        found = conn.execute(query, values).fetchone()
        if found is not None:
            raise HockeyModelError(
                f"strict export: the {what} of game {found[0]} was first read after as_of; {_FIX}"
            )
