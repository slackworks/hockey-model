"""The play-by-play publish commands of the store CLI (#332).

``pbp-export`` writes the two assets of one game and checks each one against its schema.
``pbp-index`` checks the same two files again and adds the game to the index of the season.
The shell step uploads only after both commands exit 0, so a refused asset never ships.
"""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hockey_model.pbp_export import PUBLISHED_STATUSES, export_game, withheld_games
from hockey_model.pbp_index import (
    ASSETS_PER_READ,
    Checked,
    Release,
    asset_paths,
    check_events,
    check_shifts,
    read_json_object,
    write_index,
)
from hockey_model.store.db import connect, db_path_from_env
from hockey_model.store.timestamps import iso_utc
from hockey_model.types import HockeyModelError


def _write(path: Path, payload: dict[str, Any]) -> None:
    """Write one asset as UTF-8 JSON with a last newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def pbp_export_command(args: argparse.Namespace) -> tuple[object, int]:
    """Write the two assets of one game to ``--out-dir``. A refused asset writes no file."""
    conn = connect(Path(args.db).expanduser() if args.db else db_path_from_env(os.environ))
    try:
        asset = export_game(conn, args.game)
    finally:
        conn.close()
    check_events(asset.events)
    check_shifts(asset.shifts)
    paths = asset_paths(asset, args.out_dir)
    for path, payload in zip(paths, (asset.events, asset.shifts), strict=True):
        _write(path, payload)
    return {
        "game_id": asset.game_id,
        "season": asset.season,
        "game_date": asset.game_date,
        "files": [str(path) for path in paths],
        "events": len(asset.events["events"]),
        "roster": len(asset.events["roster"]),
        "shifts": len(asset.shifts["shifts"]),
    }, 0


def _release(conn, args: argparse.Namespace, season: int, generated_at: datetime) -> Release:
    """Return the release facts of ``season``: its build time, its withheld games, and its counts.

    ``--release-assets`` is the count of the release, and ``--release-uploads`` is the number of
    assets that this run adds to it.
    """
    return Release(
        season=season,
        generated_at=iso_utc(generated_at),
        withheld=tuple(withheld_games(conn, season)),
        asset_count=args.release_assets,
        uploads=args.release_uploads,
    )


def _checked(conn, events: dict[str, Any]) -> Checked:
    """Return the reconciliation check of the observation pair that ``events`` names.

    The pair is the identity of one read, and the store makes the status and its time again under
    that same pair. A newer read is another pair, so a store that moved past this read holds no
    row for it, and the export must run again.
    """
    game_id, pbp_obs, shift_obs = events["game_id"], events["pbp_obs"], events["shift_obs"]
    row = conn.execute(
        "SELECT status, checked_at FROM latest_event_status"
        " WHERE game_id = ? AND pbp_obs = ? AND shift_obs = ?",
        (game_id, pbp_obs, shift_obs),
    ).fetchone()
    if row is None:
        raise HockeyModelError(
            f"pbp-index: the store holds no reconciliation status for game {game_id}, "
            f"read {pbp_obs}-{shift_obs}. The store moved past this read; export again."
        )
    if row[0] not in PUBLISHED_STATUSES:
        raise HockeyModelError(
            f"pbp-index: the newest reconciliation of game {game_id}, read {pbp_obs}-{shift_obs}, "
            f"is {row[0]}, which this release does not publish. The store moved past this read; "
            "export again."
        )
    return Checked(status=row[0], checked_at=row[1])


def _season(events: Path, named: int | None) -> int:
    """Return the season of the events asset, and refuse a ``--season`` that names another one.

    The store names the season of the game, so the index needs no season of its own. A game in
    the release of another season would put two seasons in one index.
    """
    payload = read_json_object(events, "pbp-index", "events asset")
    check_events(payload)
    season = payload["season"]
    if named is not None and named != season:
        raise HockeyModelError(
            f"pbp-index: the assets hold a game of season {season}, not {named}; "
            f"pass --season {season}, or leave the flag out"
        )
    return season


def pbp_index_command(args: argparse.Namespace) -> tuple[object, int]:
    """Add the game of the two assets to the index of the season.

    Both assets are read from disk and checked again, so a file that a person edited after
    ``pbp-export`` stops the run. A pair that the index lists replaces its entry, because the
    status and its time change without changing the pair.
    """
    season = _season(args.events, args.season)
    payload = read_json_object(args.events, "pbp-index", "events asset")
    conn = connect(Path(args.db).expanduser() if args.db else db_path_from_env(os.environ))
    try:
        release = _release(conn, args, season, datetime.now(UTC))
        checked = _checked(conn, payload)
    finally:
        conn.close()
    count, file_name = write_index(
        (args.events, args.shifts), release, args.existing, args.out, checked
    )
    return {
        "out": str(args.out),
        "season": release.season,
        "games": count,
        "file": file_name,
        "withheld": len(release.withheld),
    }, 0


def add_pbp_commands(add_parser) -> None:
    """Add the two publish commands to the CLI parser."""
    export = add_parser(
        "pbp-export",
        help="write the play-by-play and shift assets of one game, checked against their schemas",
    )
    export.add_argument(
        "--db", default=None, metavar="PATH", help="the store file; default is HOCKEY_MODEL_DB"
    )
    export.add_argument("--game", type=int, required=True, metavar="GAME_ID")
    export.add_argument("--out-dir", type=Path, required=True, metavar="DIR")
    index = add_parser(
        "pbp-index",
        help="check the assets of a game and add it to the index of the season",
    )
    index.add_argument(
        "--db", default=None, metavar="PATH", help="the store file; default is HOCKEY_MODEL_DB"
    )
    index.add_argument(
        "--season",
        type=int,
        default=None,
        metavar="SEASON",
        help="a check that the assets hold a game of this season; the default is their season",
    )
    index.add_argument("--events", type=Path, required=True, metavar="PATH")
    index.add_argument("--shifts", type=Path, required=True, metavar="PATH")
    index.add_argument("--existing", type=Path, default=None, metavar="PATH")
    index.add_argument(
        "--release-assets",
        type=int,
        default=0,
        metavar="COUNT",
        help="the number of assets that the release already holds; the cap check uses it",
    )
    index.add_argument(
        "--release-uploads",
        type=int,
        default=ASSETS_PER_READ + 1,
        metavar="COUNT",
        help="the number of assets that this run adds, the index included in a release that"
        " holds none; the cap check uses it",
    )
    index.add_argument("--out", type=Path, required=True, metavar="PATH")
