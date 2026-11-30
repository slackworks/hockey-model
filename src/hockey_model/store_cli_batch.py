"""The ``pbp-publish`` command: export many games of one season and write the index once (#393).

``scripts/publish-pbp.sh`` still uploads each asset, because the release calls live there. This
command holds the loop and the checks, so one run has one index write. A game that the store
cannot publish is named and does not stop the run. Design: docs/design/pbp-shift-publish.md

``--release-list`` names the assets that the release holds now. The command writes every file
that it exports before it checks the cap, so it can count the exact number of assets that the
release gains, and the shell does not work that count out a second time. A missing list means a
release that holds no asset, so the list is also the count of the release.
"""

import argparse
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hockey_model.pbp_export import GameAsset, export_game
from hockey_model.pbp_index import (
    Checked,
    asset_paths,
    check_events,
    check_shifts,
    write_index,
    write_json,
)
from hockey_model.store.db import connect, db_path_from_env
from hockey_model.store_cli_pbp import checked_of, release_of
from hockey_model.types import HockeyModelError


@dataclass(frozen=True, slots=True)
class _Exported:
    """The two files of one export, its game and season, and the check of its read."""

    game_id: int
    season: int
    events: Path
    shifts: Path
    checked: Checked


@dataclass(frozen=True, slots=True)
class _Failed:
    """A game that this run did not export, and the reason that the run reports."""

    game_id: int
    reason: str


@dataclass(frozen=True, slots=True)
class _Batch:
    """Every game that one run exported, in the order of the store, and the ones it could not."""

    season: int
    exported: tuple[_Exported, ...]
    failed: tuple[_Failed, ...]


def _reason(exc: BaseException, game_id: int) -> str:
    """Return the one-line reason of an export failure, without the command and game prefix.

    The payload and the failure line each name the game next to the reason, so the export's own
    prefix would say it a second time. A fault that is not a ``HockeyModelError`` keeps its type
    name, because its text names no operation.
    """
    message = str(exc).strip()
    if not isinstance(exc, HockeyModelError):
        first = message.splitlines()[0] if message else ""
        return f"{type(exc).__name__}: {first}" if first else type(exc).__name__
    text = message.removeprefix("pbp-export: ")
    for prefix in (f"the store holds no game {game_id}", f"game {game_id} "):
        if text.startswith(prefix):
            text = text[len(prefix) :].lstrip("; ").strip()
            break
    return text


def _parse_lines(path: Path, lines: list[str]) -> list[int]:
    """Return the game ids of ``lines``, and refuse a line that is not one."""
    games: list[int] = []
    for number, line in enumerate(lines, start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if not re.fullmatch(r"[0-9]{10}", text):
            raise HockeyModelError(
                f"pbp-publish: {path} line {number} is '{text}', which is not a ten-digit NHL "
                "game id; put one game id on each line"
            )
        games.append(int(text))
    if not games:
        raise HockeyModelError(
            f"pbp-publish: {path} holds no game id; put one game id on each line"
        )
    return games


def _games_file(path: Path) -> list[int]:
    """Return the game ids of a file that holds one id per line.

    A blank line and a line that starts with ``#`` are skipped, so a file that lists the games
    of a season can carry a heading. A line that is not a ten-digit game id names itself, so
    the reader fixes that line instead of guessing which line the run dropped.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise HockeyModelError(
            f"pbp-publish: cannot read the game list {path}: {exc}; pass the path of a file "
            "that holds one NHL game id per line"
        ) from exc
    return _parse_lines(path, lines)


def _season_games(conn, season: int) -> list[int]:
    """Return every game that the store holds for ``season``, oldest first."""
    rows = conn.execute(
        "SELECT game_id FROM latest_games WHERE season = ? ORDER BY start_utc, game_id",
        (season,),
    ).fetchall()
    if not rows:
        raise HockeyModelError(
            f"pbp-publish: the store holds no game of season {season}; read the season with "
            "`hockey-model refresh --backfill-from`, or name the games with --games-file"
        )
    return [row[0] for row in rows]


def _wanted(args: argparse.Namespace, conn) -> list[int]:
    """Return the games that one of the three game flags names, in one order.

    A game named twice is published once, because a second read of one game of the same run
    would add the same entry.
    """
    if args.all_games:
        if args.season is None:
            raise HockeyModelError(
                "pbp-publish: --all-games needs --season, because the flag names the games of "
                "one season; pass --season, or name the games with --games-file"
            )
        return _season_games(conn, args.season)
    if args.games_file is not None:
        return list(dict.fromkeys(_games_file(args.games_file)))
    if args.game is not None:
        return [args.game]
    raise HockeyModelError(
        "pbp-publish: name the games with --all-games for the games of --season, with "
        "--games-file for a list of ids, or with --game for one id"
    )


def _release_names(path: Path | None) -> list[str]:
    """Return the asset names of the release, and refuse a list that cannot be read.

    A missing path means a release that does not exist yet, so it holds no asset.
    """
    if path is None:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise HockeyModelError(
            f"pbp-publish: cannot read the release asset list {path}: {exc}; write one asset "
            "name per line, or leave the flag out for a release that does not exist yet"
        ) from exc
    return [line.strip() for line in text.splitlines() if line.strip()]


def _uploads(exported: Sequence[_Exported], names: Sequence[str], index_name: str) -> int:
    """Return the number of assets that this run adds to the release.

    The release holds every asset that an earlier run uploaded, so a file whose name is on the
    release adds no slot. The index adds one only when the release has no index to replace.

    The count is a set difference, so two assets of one name would count as one slot. An asset
    name holds the game and its two observation ids, so that cannot happen here, and a name that
    repeats is refused rather than undercounted.
    """
    held = set(names)
    written = [path.name for item in exported for path in (item.events, item.shifts)]
    if len(set(written)) != len(written):
        raise HockeyModelError(
            f"pbp-publish: two assets of this run share a file name, so the cap check cannot "
            f"count them: {', '.join(sorted(written))}; export again"
        )
    return len(set(written) - held) + (0 if index_name in held else 1)


def _export_one(conn, game_id: int, out_dir: Path) -> _Exported:
    """Export one game into ``out_dir``, check both assets, and keep the files of the read.

    The reconciliation check runs before the files are written, so a game that the store moved
    past leaves no file for a later step to upload.
    """
    asset: GameAsset = export_game(conn, game_id)
    check_events(asset.events)
    check_shifts(asset.shifts)
    checked = checked_of(conn, game_id, *asset.obs)
    paths = asset_paths(asset, out_dir)
    for path, payload in zip(paths, (asset.events, asset.shifts), strict=True):
        write_json(path, payload)
    return _Exported(game_id, asset.season, paths[0], paths[1], checked)


def _export_all(conn, games: list[int], out_dir: Path) -> tuple[list[_Exported], list[_Failed]]:
    """Export each game that the store can publish, and keep the reason for each one it cannot.

    One failed game does not stop the run. The caller uploads the files of the games that
    passed, writes the index once, and exits non-zero for the ones that failed. A damaged store
    row fails its own game, and the other games of the run still go up.

    The catch is every exception, because the boundary is one game of a run that a person waits
    for. A fault of the output directory is caught here too, and it fails each remaining game
    with the same reason rather than losing the files of the games that are already written.

    Each failure prints at once, because the index write can refuse the run after the export.
    """
    exported: list[_Exported] = []
    failed: list[_Failed] = []
    for game_id in games:
        try:
            exported.append(_export_one(conn, game_id, out_dir))
        except Exception as exc:  # noqa: BLE001  # one game must not lose the others
            reason = _reason(exc, game_id)
            failed.append(_Failed(game_id, reason))
            print(f"pbp-publish: game {game_id} failed: {reason}", file=sys.stderr)
    return exported, failed


def _failure_lines(failed: tuple[_Failed, ...]) -> str:
    """Return one line for each failed game, so a run says which games it did not publish."""
    return "".join(f"\n  game {item.game_id}: {item.reason}" for item in failed)


def _season_of(exported: Sequence[_Exported]) -> int:
    """Return the season of the games of one run, and refuse a run that mixes two seasons.

    The export of a game carries its season, so this reads no second row of the store.
    """
    seasons = sorted({item.season for item in exported})
    if len(seasons) != 1:
        named = ", ".join(str(season) for season in seasons)
        raise HockeyModelError(
            f"pbp-publish: the games of this run hold {len(seasons)} seasons ({named}), and one "
            "release holds one season; publish each season in its own run"
        )
    return seasons[0]


def _batch(args: argparse.Namespace) -> _Batch:
    """Export every wanted game of one run, and refuse a run that exported no game."""
    conn = connect(Path(args.db).expanduser() if args.db else db_path_from_env(os.environ))
    try:
        games = _wanted(args, conn)
        exported, failed = _export_all(conn, games, args.out_dir)
    finally:
        conn.close()
    if not exported:
        raise HockeyModelError(
            f"pbp-publish: the store publishes none of the {len(games)} game(s) that this "
            "run names, so the index has no entry to add. Each failed game is named below."
            f"{_failure_lines(tuple(failed))}"
        )
    season = _season_of(exported)
    if args.season is not None and args.season != season:
        raise HockeyModelError(
            f"pbp-publish: the games of this run are of season {season}, not {args.season}, and "
            f"--season names the release tag; pass --season {season}, or leave the flag out"
        )
    return _Batch(season=season, exported=tuple(exported), failed=tuple(failed))


def _index_write(batch: _Batch, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    """Write the index of the season once, with the entry of every game that this run exported."""
    conn = connect(Path(args.db).expanduser() if args.db else db_path_from_env(os.environ))
    try:
        names = _release_names(args.release_list)
        uploads = _uploads(batch.exported, names, args.out.name)
        release = release_of(conn, batch.season, len(names), uploads)
    finally:
        conn.close()
    reads = [((item.events, item.shifts), item.checked) for item in batch.exported]
    count, file_name = write_index(reads, release, args.existing, args.out)
    payload = {
        "season": batch.season,
        "published": [item.game_id for item in batch.exported],
        "failed": [{"game_id": item.game_id, "reason": item.reason} for item in batch.failed],
        "games": count,
        "file": file_name,
        "files": [str(path) for item in batch.exported for path in (item.events, item.shifts)],
    }
    return payload, 1 if batch.failed else 0


def pbp_publish_command(args: argparse.Namespace) -> tuple[object, int]:
    """Export every game of the run, and write the index of the season one time."""
    batch = _batch(args)
    return _index_write(batch, args)


def add_batch_command(add_parser) -> None:
    """Add the command that publishes many games of one season in one run."""
    publish = add_parser(
        "pbp-publish",
        help="export many games of one season, publish each one, and write the index once",
    )
    group = publish.add_mutually_exclusive_group()
    group.add_argument(
        "--all-games",
        action="store_true",
        help="publish every game that the store holds for --season",
    )
    group.add_argument(
        "--games-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="publish the games that this file names, one ten-digit game id per line; a blank"
        " line and a line that starts with # are skipped",
    )
    group.add_argument(
        "--game",
        type=int,
        default=None,
        metavar="GAME_ID",
        help="publish one game by its NHL game id",
    )
    publish.add_argument(
        "--db", default=None, metavar="PATH", help="the store file; default is HOCKEY_MODEL_DB"
    )
    publish.add_argument(
        "--season",
        type=int,
        default=None,
        metavar="SEASON",
        help="the season of the release; --all-games needs it, and a run of --games-file checks"
        " it against the season of the games",
    )
    publish.add_argument("--out-dir", type=Path, required=True, metavar="DIR")
    publish.add_argument("--existing", type=Path, default=None, metavar="PATH")
    publish.add_argument(
        "--release-list",
        type=Path,
        default=None,
        metavar="PATH",
        help="a file of the asset names of the release, one name per line; the command counts"
        " the assets of the release and the assets that this run adds. A missing path means a"
        " release that holds no asset",
    )
    publish.add_argument("--out", type=Path, required=True, metavar="PATH")
