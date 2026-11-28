"""Shared helpers for the tests of the sportsbettr import (#35): a fake sportsbettr store."""

import json
import sqlite3
from pathlib import Path

from refresh_support import fixture

GAME = "2025020709"
STAMP = 1_792_960_343
PLAY_COLUMNS = (
    "game_id TEXT NOT NULL, event_id INTEGER NOT NULL, period INTEGER, time_in_period TEXT,"
    " time_remaining TEXT, situation_code TEXT, type_desc_key TEXT, sort_order INTEGER,"
    " event_owner_team_id INTEGER, x_coord INTEGER, y_coord INTEGER, zone_code TEXT,"
    " shooting_player_id INTEGER, blocking_player_id INTEGER, goalie_in_net_id INTEGER,"
    " raw_json TEXT NOT NULL, PRIMARY KEY (game_id, event_id)"
)
FETCH_COLUMNS = "game_id TEXT PRIMARY KEY, fetched_ts INTEGER NOT NULL, play_count INTEGER NOT NULL"


def saved_plays(count: int | None = None) -> list[dict]:
    """The plays of the saved game, or the first ``count`` of them."""
    found = json.loads(fixture("nhl/pbp_2025020709.json"))["plays"]
    return found if count is None else found[:count]


def make_source(
    path: Path,
    games: dict[str, tuple[object, int | None, list[dict]]],
    orphans: dict | None = None,
    *,
    play_columns: str = PLAY_COLUMNS,
    fetch_columns: str = FETCH_COLUMNS,
) -> Path:
    """Write a sportsbettr store: ``game -> (fetched_ts, play_count, plays)``.

    ``orphans`` are games with plays and no fetch marker. The column lists replace the real ones.
    """
    store = sqlite3.connect(path)
    store.execute(f"CREATE TABLE nhl_plays ({play_columns})")
    store.execute(f"CREATE TABLE nhl_play_fetches ({fetch_columns})")
    for game_id, (stamp, count, found) in {**games, **(orphans or {})}.items():
        for play in found:
            store.execute(
                "INSERT INTO nhl_plays (game_id, event_id, sort_order, raw_json) VALUES (?,?,?,?)",
                (game_id, play["eventId"], play["sortOrder"], json.dumps(play)),
            )
        if game_id in games:
            store.execute(
                "INSERT INTO nhl_play_fetches VALUES (?,?,?)",
                (game_id, stamp, len(found) if count is None else count),
            )
    store.commit()
    store.close()
    return path
