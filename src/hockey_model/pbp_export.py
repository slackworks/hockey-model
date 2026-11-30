"""Build the published play-by-play and shift asset of one game (#332).

A consumer reads release assets, never the store. One asset holds the events and the roster
of a game, and another holds its stints. Every asset names the observation that produced it
and the time of that read, so a consumer tells a correction from a new event.
Design: docs/design/pbp-shift-publish.md
"""

import json
import sqlite3
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from hockey_model.game_day import game_day_of
from hockey_model.reconcile_toi import strength_of
from hockey_model.stints import Stint
from hockey_model.store.timestamps import parse_iso_utc
from hockey_model.types import HockeyModelError

SCHEMA_VERSION = 2

# A game is published when its newest reconciliation is not refused. A provisional game is
# published because a consumer needs the data before the last revisit.
PUBLISHED_STATUSES = ("reconciled", "provisional")

# The check list of a game that the store holds no status row for. It is not a failed check, so
# an index tells that state apart from an incomplete reconciliation.
NO_STATUS = "no_status"

# The check list of a game whose status notes cannot be read. The game stays withheld, because
# its reconciliation says nothing that the release can publish.
UNREADABLE_NOTES = "unreadable_notes"

EVENT_FIELDS = (
    "event_id",
    "sort_order",
    "period",
    "period_type",
    "period_second",
    "game_second",
    "type",
    "situation_code",
    "owner_team",
    "x",
    "y",
    "attack_x_sign",
    "zone",
    "shot_type",
    "player1",
    "player2",
    "player3",
    "goalie_in_net",
    "home_score",
    "away_score",
    "game_state",
)

ROSTER_FIELDS = ("player_id", "team", "position")

STINT_FIELDS = (
    "stint",
    "period",
    "start_second",
    "end_second",
    "home_skaters",
    "away_skaters",
    "home_goalies",
    "away_goalies",
)

PLAYER_LISTS = ("home_skaters", "away_skaters", "home_goalies", "away_goalies")


@dataclass(frozen=True, slots=True)
class Read:
    """One observation that an asset names: where it came from and when it was read."""

    obs_id: int
    source: str
    fetched_at: str


@dataclass(frozen=True, slots=True)
class GameAsset:
    """The two assets of one game, and the game facts that name them."""

    game_id: int
    season: int
    game_date: str
    obs: tuple[int, int]
    events: dict[str, Any]
    shifts: dict[str, Any]


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[dict[str, Any]]:
    """Return each row of a query as a dict named by the selected columns.

    The store connection holds no row factory, so the names come from the cursor.
    """
    cursor = conn.execute(sql, params)
    names = [column[0] for column in cursor.description or ()]
    return [dict(zip(names, row, strict=True)) for row in cursor]


def _select(
    conn: sqlite3.Connection, columns: Iterable[str], sql: str, params: tuple[object, ...]
) -> list[dict[str, Any]]:
    return _rows(conn, f"SELECT {', '.join(columns)} {sql}", params)


def _game(conn: sqlite3.Connection, game_id: int) -> dict[str, Any]:
    rows = _select(
        conn,
        ("game_id", "season", "game_type", "start_utc", "home", "away"),
        "FROM latest_games WHERE game_id = ?",
        (game_id,),
    )
    if not rows:
        raise HockeyModelError(
            f"pbp-export: the store holds no game {game_id}; read the game before its export"
        )
    game = rows[0]
    for column, fix in (
        ("season", "the release tag needs it"),
        ("start_utc", "the index needs its game date"),
        ("game_type", "both assets name it"),
        ("home", "both assets name it"),
        ("away", "both assets name it"),
    ):
        if game[column] is None:
            raise HockeyModelError(
                f"pbp-export: game {game_id} has no {column}, and {fix}; read the game again"
            )
    return game


def _status(conn: sqlite3.Connection, game_id: int) -> dict[str, Any]:
    """Return the newest status of the game, and refuse a game that is not publishable."""
    rows = _select(
        conn,
        ("pbp_obs", "shift_obs", "status", "checked_at"),
        "FROM latest_event_status WHERE game_id = ?",
        (game_id,),
    )
    if not rows:
        raise HockeyModelError(
            f"pbp-export: game {game_id} has no reconciliation status; run store reconcile"
        )
    status = rows[0]
    if status["status"] not in PUBLISHED_STATUSES:
        raise HockeyModelError(
            f"pbp-export: game {game_id} is {status['status']}, so it is not published; "
            "fix the failed checks, or leave the game out of the release"
        )
    return status


def _read(conn: sqlite3.Connection, obs_id: int) -> Read:
    """Return the observation that an asset names.

    The status view lists only a row whose two observations the store still holds. A store that
    breaks that rule stops the export with a named error, not an index fault.
    """
    rows = _select(conn, ("source", "fetched_at"), "FROM observations WHERE obs_id = ?", (obs_id,))
    if not rows:
        raise HockeyModelError(
            f"pbp-export: the store holds no observation {obs_id}, which a status row names; "
            "run store reconcile for the game"
        )
    return Read(obs_id, rows[0]["source"], rows[0]["fetched_at"])


def _stint_of(row: dict[str, Any]) -> Stint:
    """Return the ``Stint`` that a stored row holds. The row then loses its encoded lists."""
    lists = {column: json.loads(row[column]) for column in PLAYER_LISTS}
    return Stint(
        period=row["period"],
        start=row["start_second"],
        end=row["end_second"],
        home_skaters=tuple(lists["home_skaters"]),
        away_skaters=tuple(lists["away_skaters"]),
        home_goalies=tuple(lists["home_goalies"]),
        away_goalies=tuple(lists["away_goalies"]),
    )


def _with_strength(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return each stint row with its strength added, and with its player ids as JSON lists.

    The strength reads the goalie lists, so a team that plays with no goalie does not count its
    extra attacker: a 6-on-5 window is even strength.
    """
    for row in rows:
        stint = _stint_of(row)
        row["home_strength"], row["away_strength"] = strength_of(stint)
        for column in PLAYER_LISTS:
            row[column] = list(getattr(stint, column))
    return rows


def _game_facts(game: dict[str, Any], status: dict[str, Any], read: Read) -> dict[str, Any]:
    """Return the fields that both assets of a game carry."""
    return {
        "schema_version": SCHEMA_VERSION,
        "game_id": game["game_id"],
        "season": game["season"],
        "game_date": game_day_of(parse_iso_utc(game["start_utc"])).isoformat(),
        "game_type": game["game_type"],
        "start_utc": game["start_utc"],
        "home": game["home"],
        "away": game["away"],
        "source": read.source,
        "source_obs_id": read.obs_id,
        "source_fetched_at": read.fetched_at,
        "pbp_obs": status["pbp_obs"],
        "shift_obs": status["shift_obs"],
    }


def _events_asset(
    game: dict[str, Any], status: dict[str, Any], read: Read, events, roster
) -> dict[str, Any]:
    return {
        **_game_facts(game, status, read),
        "kind": "events",
        "shifts_file": asset_name(game["season"], game["game_id"], _obs(status), shifts=True),
        "events": events,
        "roster": roster,
    }


def _shifts_asset(
    game: dict[str, Any], status: dict[str, Any], read: Read, shifts
) -> dict[str, Any]:
    return {**_game_facts(game, status, read), "kind": "shifts", "shifts": shifts}


def _obs(status: dict[str, Any]) -> tuple[int, int]:
    """Return the pair of observations that one reconciliation read."""
    return (status["pbp_obs"], status["shift_obs"])


def export_game(conn: sqlite3.Connection, game_id: int) -> GameAsset:
    """Return the events asset and the shifts asset of one publishable game.

    A game that the store does not hold, a game with no status, and a game whose newest
    reconciliation failed all raise a ``HockeyModelError`` that names the game and the fix.
    """
    game = _game(conn, game_id)
    status = _status(conn, game_id)
    events_read = _read(conn, status["pbp_obs"])
    shifts_read = _read(conn, status["shift_obs"])
    events = _events_asset(
        game,
        status,
        events_read,
        _select(
            conn,
            EVENT_FIELDS,
            "FROM pbp_events WHERE obs_id = ? ORDER BY sort_order",
            (events_read.obs_id,),
        ),
        _select(
            conn,
            ROSTER_FIELDS,
            "FROM pbp_roster WHERE obs_id = ? ORDER BY player_id",
            (events_read.obs_id,),
        ),
    )
    shifts = _shifts_asset(
        game,
        status,
        shifts_read,
        _with_strength(
            _select(
                conn,
                STINT_FIELDS,
                "FROM stints WHERE pbp_obs = ? AND shift_obs = ? ORDER BY stint",
                (status["pbp_obs"], status["shift_obs"]),
            )
        ),
    )
    return GameAsset(
        game_id=game_id,
        season=game["season"],
        game_date=events["game_date"],
        obs=_obs(status),
        events=events,
        shifts=shifts,
    )


def asset_name(season: int, game_id: int, obs: tuple[int, int], *, shifts: bool) -> str:
    """Return the file name of one asset, named by the game and the reconciliation it holds.

    The name carries the two observation ids, so a later reconciliation of the same game writes a
    new file and the earlier asset stays in place.
    """
    suffix = "-shifts" if shifts else ""
    return f"pbp-{season}-{game_id}-{obs[0]}-{obs[1]}{suffix}.json"


def withheld_games(conn: sqlite3.Connection, season: int) -> list[tuple[int, tuple[str, ...]]]:
    """Return the game of ``season`` that the newest reconciliation withheld, and why.

    A game is withheld when its status is ``incomplete``, or when the store holds no status for
    it at all. The checks that did not pass are named, so the index says what the release misses.
    """
    rows = _rows(
        conn,
        "SELECT g.game_id, t.status, t.notes FROM latest_games g"
        " LEFT JOIN latest_event_status t ON t.game_id = g.game_id"
        " WHERE g.season = ? AND (t.status IS NULL OR t.status = 'incomplete')"
        " ORDER BY g.game_id",
        (season,),
    )
    return [(row["game_id"], _failed_checks(row)) for row in rows]


def _failed_checks(row: dict[str, Any]) -> tuple[str, ...]:
    """Return the name of each check that a status row records as failed.

    A notes value of the wrong shape withholds the game under its own check name, because the
    other games of the season still publish and the index needs a list that holds every game.
    The game id goes to stderr, so the operator reconciles the game that the row names.
    """
    if row["status"] is None:
        return (NO_STATUS,)
    try:
        results = json.loads(row["notes"])
        failed = [entry["check"] for entry in results if not entry["passed"]]
    except (ValueError, TypeError, KeyError) as exc:
        print(
            f"pbp-export: game {row['game_id']} has status notes that are not a list of checks "
            f"({exc}); run store reconcile for that game",
            file=sys.stderr,
        )
        return (UNREADABLE_NOTES,)
    return tuple(failed)
