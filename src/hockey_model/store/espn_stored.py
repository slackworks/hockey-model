"""What the store already holds of the ESPN event feeds, so a refresh makes fewer requests (#35).

The ESPN summary step asks for the scoreboard of a game day to learn the ESPN event id of a game.
The store can often answer that question: an earlier read of the summary of the game names the
event in its URL, and a recent read of the scoreboard of the day is archived with its bytes.
Design: docs/design/pbp-shift-dataset.md
"""

import json
import sqlite3
from datetime import datetime

from hockey_model.sources.espn import EVENT_ID
from hockey_model.sources.espn_events import EspnEvent, parse_scoreboard_events
from hockey_model.sources.shape_errors import SourceParseError
from hockey_model.store.archive import SHAPE_ERROR, observations_for, payload_bytes
from hockey_model.store.db import StoreError
from hockey_model.store.source_reads import ESPN_EVENTS, ESPN_SUMMARY
from hockey_model.store.timestamps import iso_utc

EVENT_PARAM = "event="


def prior_event_id(conn: sqlite3.Connection, game_id: int) -> str | None:
    """Return the ESPN event id that the newest summary read of the game asked for, or None.

    A read that worked, one that failed at the host, and a pending one name the event in their
    URL. A refused read gives None, because the event may be the wrong one, and the scoreboard
    says which. The id is checked as a shape, and a URL with no valid id gives None.
    """
    reads = observations_for(conn, ESPN_SUMMARY, str(game_id))
    if not reads or reads[-1].status == SHAPE_ERROR or EVENT_PARAM not in reads[-1].url:
        return None
    event_id = reads[-1].url.rsplit(EVENT_PARAM, 1)[1]
    return event_id if EVENT_ID.fullmatch(event_id) else None


def stored_board(conn: sqlite3.Connection, url: str, since: datetime) -> list[EspnEvent] | None:
    """Return the events of the newest good read of scoreboard ``url`` made at ``since`` or later.

    A stored read that has no bytes, that the archive cannot return, or that no longer parses
    gives None. The caller then asks the network, which names the fault if it persists.
    """
    row = conn.execute(
        "SELECT sha256 FROM observations WHERE source = ? AND url = ? AND status = 'ok'"
        " AND sha256 IS NOT NULL AND fetched_at >= ? ORDER BY obs_id DESC LIMIT 1",
        (ESPN_EVENTS, url, iso_utc(since)),
    ).fetchone()
    if row is None:
        return None
    try:
        return parse_scoreboard_events(json.loads(payload_bytes(conn, row[0])))
    except ValueError, SourceParseError, StoreError:
        return None
