"""The published contract of the play-by-play release: its schemas and its index (#332).

A consumer reads ``pbp-<season>-<game_id>.json``, its ``-shifts.json``, and ``index-pbp-<season>
.json`` from one release. The three schema files sit beside this module and ship in the wheel.
``docs/design/pbp-shift-publish.md`` says when ``SCHEMA_VERSION`` changes.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hockey_model.json_schema import packaged_schema, read_json_object, validate_json
from hockey_model.pbp_export import NO_STATUS, SCHEMA_VERSION, GameAsset, asset_name
from hockey_model.types import HockeyModelError

EVENTS_SCHEMA_FILE = "pbp_events.schema.json"
SHIFTS_SCHEMA_FILE = "pbp_shifts.schema.json"
INDEX_SCHEMA_FILE = "pbp_index.schema.json"

# GitHub allows 1,000 assets in one release, and each file must stay under 2 GiB. One read is
# two assets, and the index is one more, so a release holds at most 499 reads.
MAX_RELEASE_ASSETS = 1000
ASSETS_PER_READ = 2


@dataclass(frozen=True, slots=True)
class Release:
    """The facts of one release that an index write needs.

    ``withheld`` is one pair for each game of the season that the store does not publish, and its
    check list is ``("no_status",)`` for a game with no status row.

    ``asset_count`` is the number of assets that the release holds now, and ``uploads`` is the
    number of those assets that this run adds. The count of the release already holds its index,
    so a run that only replaces a listed entry adds no asset and passes the cap. The check counts
    both, because an orphan asset of a failed run uses a slot too.
    """

    season: int
    generated_at: str
    withheld: tuple[tuple[int, tuple[str, ...]], ...]
    asset_count: int
    uploads: int


@dataclass(frozen=True, slots=True)
class Checked:
    """The newest reconciliation check of one game: its status, and when it ran.

    The store makes both again on every reconcile, so the index carries them and the assets do not.
    """

    status: str
    checked_at: str


def check_events(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is an events asset of this schema version."""
    validate_json(payload, packaged_schema(EVENTS_SCHEMA_FILE), EVENTS_SCHEMA_FILE)


def check_shifts(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is a shifts asset of this schema version."""
    validate_json(payload, packaged_schema(SHIFTS_SCHEMA_FILE), SHIFTS_SCHEMA_FILE)


def check_index(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is an index of this schema version."""
    validate_json(payload, packaged_schema(INDEX_SCHEMA_FILE), INDEX_SCHEMA_FILE)


def release_names(path: Path | None) -> list[str]:
    """Return the asset names of the release, and refuse a list that cannot be read.

    A missing path means a release that does not exist yet, so it holds no asset. The list is
    the one input of both publish commands, so a release is counted the same way each time.
    """
    if path is None:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise HockeyModelError(
            f"pbp-index: cannot read the release asset list {path}: {exc}; write one asset "
            "name per line, or leave the flag out for a release that does not exist yet"
        ) from exc
    return [line.strip() for line in text.splitlines() if line.strip()]


def uploads_of(written: Iterable[str], held: Sequence[str], index_name: str) -> int:
    """Return the number of assets that a run adds to a release that holds ``held``.

    The release holds every asset that an earlier run uploaded, so a file whose name is on the
    release adds no slot. The index adds one only when the release has no index to replace. An
    asset name holds the game and its two observation ids, so two assets of one name cannot
    reach this count.
    """
    names = set(held)
    return len(set(written) - names) + (0 if index_name in names else 1)


def sha256_file(path: Path) -> str:
    """Return the sha256 of the bytes of ``path``."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Write one asset or one index as UTF-8 JSON with a last newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def require_valid(events_path: Path, shifts_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read both assets of one reconciliation and refuse either one that fails its schema.

    The refusal names the schema and the JSON path, and it stops the run before any upload.
    """
    events = read_json_object(events_path, "pbp-index", "events asset")
    check_events(events)
    shifts = read_json_object(shifts_path, "pbp-index", "shifts asset")
    check_shifts(shifts)
    _require_one_read(events_path, events, shifts_path, shifts)
    return events, shifts


def _require_one_read(
    events_path: Path,
    events: Mapping[str, Any],
    shifts_path: Path,
    shifts: Mapping[str, Any],
) -> None:
    """Refuse two assets of different games, or of two different reads of one game.

    The two observation ids are the identity of one reconciliation. A consumer that joins the
    stints of one asset to the events of another reads rows of two different reads.
    """
    described = (events_path, _identity(events)), (shifts_path, _identity(shifts))
    if described[0][1] != described[1][1]:
        named = "; ".join(
            f"{path} is game {game_id}, read {pbp}-{shift}"
            for path, (game_id, pbp, shift) in described
        )
        raise HockeyModelError(f"pbp-index: {named}; pass the two assets of one game read")


def _identity(payload: Mapping[str, Any]) -> tuple[int, int, int]:
    """Return the game and the reconciliation that one asset holds."""
    return payload["game_id"], payload["pbp_obs"], payload["shift_obs"]


def _require_release(
    assets: tuple[Path, Path],
    payloads: tuple[Mapping[str, Any], Mapping[str, Any]],
    release: Release,
) -> None:
    """Refuse an asset of another season, or a file the release would not hold under that name."""
    for payload, path, is_shifts in zip(payloads, assets, (False, True), strict=True):
        if payload["season"] != release.season:
            raise HockeyModelError(
                f"pbp-index: {path} is for season {payload['season']}, not {release.season}; "
                "pass the asset of the release"
            )
        obs = (payload["pbp_obs"], payload["shift_obs"])
        expected = asset_name(payload["season"], payload["game_id"], obs, shifts=is_shifts)
        if path.name != expected:
            raise HockeyModelError(
                f"pbp-index: {path} holds game {payload['game_id']} and is named {path.name}; "
                f"rename it to {expected}"
            )


def index_entry(
    events: Mapping[str, Any],
    events_path: Path,
    shifts_path: Path,
    checked: Checked,
) -> dict[str, Any]:
    """Return the index entry of one reconciliation, from its assets and the bytes on disk.

    The entry carries the status and the time of the newest check, not the asset. A store operation
    changes both without changing the observation pair, and a published asset never changes.
    """
    obs = (events["pbp_obs"], events["shift_obs"])
    return {
        "game_id": events["game_id"],
        "pbp_obs": obs[0],
        "shift_obs": obs[1],
        "game_date": events["game_date"],
        "status": checked.status,
        "checked_at": checked.checked_at,
        "file": events_path.name,
        "sha256": sha256_file(events_path),
        "shifts_file": shifts_path.name,
        "shifts_sha256": sha256_file(shifts_path),
    }


def _without_incomplete_reconciles(
    games: list[dict[str, Any]], release: Release
) -> list[dict[str, Any]]:
    """Return the entries of ``games`` apart from those whose newest reconciliation failed.

    The store is the authority on a status, so the entry of a listed game leaves the list when a
    later reconciliation of that game is ``incomplete``. The assets of the game stay on the
    release, because a published asset never changes, and the game then appears under ``withheld``.
    A game with no status row keeps its entry, because a rebuild invalidation leaves that state
    for a short time, and the release holds the game over those hours.
    """
    failed = {game_id for game_id, checks in release.withheld if checks != (NO_STATUS,)}
    return [game for game in games if game["game_id"] not in failed]


def add_games(
    index: Mapping[str, Any] | None,
    reads: Sequence[tuple[tuple[Path, Path], Mapping[str, Any], Checked]],
    release: Release,
) -> dict[str, Any]:
    """Return the index of the release with the read of each item of ``reads`` added.

    One run exports many games and writes the index once, so this command takes the whole run.
    The release keeps every read of every game. An entry whose reconciliation is already listed
    keeps its place. The date range covers every listed game.
    """
    if not reads:
        raise HockeyModelError(
            "pbp-index: the run names no game read to add, so the index has no entry; "
            "pass the assets of at least one game"
        )
    games: list[dict[str, Any]] = []
    if index is not None:
        check_index(index)
        if index["season"] != release.season:
            raise HockeyModelError(
                f"pbp-index: the index is for season {index['season']}, not {release.season}; "
                "pass the index of the same release"
            )
        games = list(index["games"])
    # A reconcile of a listed pair replaces its entry instead of adding a second one. The store
    # makes the status and its time again without changing the pair, and the index carries both,
    # so the entry of a listed read is the one record that can change. The sort below puts a
    # replaced entry back in its place, so an equal entry gives an equal index, and the run
    # writes the index that the release holds.
    listed = {(game["game_id"], game["pbp_obs"], game["shift_obs"]): game for game in games}
    for assets, events, checked in reads:
        key = (events["game_id"], events["pbp_obs"], events["shift_obs"])
        listed[key] = index_entry(events, *assets, checked)
    # The filter runs after the merge, because the store moved past a read of this run too: the
    # export loop of a season takes minutes, and store reconcile writes while it runs. A read
    # whose game the store now withholds would otherwise hold an entry and a withheld row.
    games = _without_incomplete_reconciles(list(listed.values()), release)
    # The release holds every asset that an earlier run uploaded, and some of them are not in the
    # index: a partial run, a lost index update, or a rebuilt read. So the count comes from the
    # release and not from the list that this command extends.
    if release.asset_count + release.uploads > MAX_RELEASE_ASSETS:
        raise HockeyModelError(
            f"pbp-index: season {release.season} holds {release.asset_count} assets, and this run "
            f"adds {release.uploads}. One release holds at most {MAX_RELEASE_ASSETS}; "
            "split the season into a second release"
        )
    games.sort(
        key=lambda game: (game["game_date"], game["game_id"], game["pbp_obs"], game["shift_obs"])
    )
    if not games:
        raise HockeyModelError(
            "pbp-index: the store withholds every game that the index would list, so the index "
            "has no game and no date range; run store reconcile for the games that it names in "
            "the withheld list"
        )
    dates = [game["game_date"] for game in games]
    published = {game["game_id"] for game in games}
    result = {
        "schema_version": SCHEMA_VERSION,
        "season": release.season,
        "generated_at": release.generated_at,
        "first_game_date": dates[0],
        "last_game_date": dates[-1],
        "games": games,
        # A game that this run read to a publishable status holds an entry above, so a store that
        # still withholds it must not also list it here: a consumer that adds up the two lists
        # would count it twice. A game that the store withholds holds no entry above, because the
        # filter before this one removed it.
        "withheld": [
            {"game_id": game_id, "failed_checks": list(checks)}
            for game_id, checks in release.withheld
            if game_id not in published
        ],
    }
    check_index(result)
    return result


def write_index(
    reads: Sequence[tuple[tuple[Path, Path], Checked]],
    release: Release,
    existing: Path | None,
    out: Path,
) -> int:
    """Write the index of the release with the read of each item of ``reads`` added.

    Return the number of games that the index lists, which covers every earlier run too.
    """
    index = read_json_object(existing, "pbp-index", "index") if existing is not None else None
    checked_reads: list[tuple[tuple[Path, Path], Mapping[str, Any], Checked]] = []
    for assets, checked in reads:
        events, shifts = require_valid(*assets)
        _require_release(assets, (events, shifts), release)
        checked_reads.append((assets, events, checked))
    result = add_games(index, checked_reads, release)
    write_json(out, result)
    return len(result["games"])


def asset_paths(asset: GameAsset, out_dir: Path) -> tuple[Path, Path]:
    """Return the two paths that one game read is written to."""
    return (
        out_dir / asset_name(asset.season, asset.game_id, asset.obs, shifts=False),
        out_dir / asset_name(asset.season, asset.game_id, asset.obs, shifts=True),
    )
