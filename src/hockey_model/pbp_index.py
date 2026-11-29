"""The published contract of the play-by-play release: its schemas and its index (#332).

A consumer reads ``pbp-<season>-<game_id>.json``, its ``-shifts.json``, and ``index-pbp-<season>
.json`` from one release. The three schema files sit beside this module and ship in the wheel.
``docs/design/pbp-shift-publish.md`` says when ``SCHEMA_VERSION`` changes.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from hockey_model.json_schema import validate_json
from hockey_model.pbp_export import SCHEMA_VERSION, GameAsset, asset_name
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
    """The facts of one release that an index write needs."""

    season: int
    generated_at: str
    withheld: tuple[tuple[int, tuple[str, ...]], ...]


@cache
def packaged_schema(file_name: str) -> dict[str, Any]:
    """Return the JSON Schema that ships beside this package, read once."""
    try:
        text = resources.files("hockey_model").joinpath(file_name).read_text(encoding="utf-8")
    except OSError as exc:
        raise HockeyModelError(
            f"cannot read the schema file {file_name} from the installed package: {exc}; "
            "reinstall the hockey-model wheel"
        ) from exc
    return json.loads(text)


def check_events(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is an events asset of this schema version."""
    validate_json(payload, packaged_schema(EVENTS_SCHEMA_FILE), EVENTS_SCHEMA_FILE)


def check_shifts(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is a shifts asset of this schema version."""
    validate_json(payload, packaged_schema(SHIFTS_SCHEMA_FILE), SHIFTS_SCHEMA_FILE)


def check_index(payload: Mapping[str, Any]) -> None:
    """Raise ``HockeyModelError`` unless ``payload`` is an index of this schema version."""
    validate_json(payload, packaged_schema(INDEX_SCHEMA_FILE), INDEX_SCHEMA_FILE)


def sha256_file(path: Path) -> str:
    """Return the sha256 of the bytes of ``path``."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json_object(path: Path, command: str, role: str) -> dict[str, Any]:
    """Return the JSON object in the file ``path``. ``command`` and ``role`` name it in an error."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HockeyModelError(
            f"{command}: cannot read the {role} {path}: {error}; pass the path of a JSON file"
        ) from error
    if not isinstance(payload, dict):
        raise HockeyModelError(
            f"{command}: the {role} {path} is not a JSON object; pass the path of a JSON file"
        )
    return payload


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
    faces = (events_path, events), (shifts_path, shifts)
    reads = [((path, payload), _identity(payload)) for path, payload in faces]
    if reads[0][1] != reads[1][1]:
        named = "; ".join(
            f"{path} is game {game_id}, read {pbp}-{shift}"
            for (path, _), (game_id, pbp, shift) in reads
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


def index_entry(events: Mapping[str, Any], events_path: Path, shifts_path: Path) -> dict[str, Any]:
    """Return the index entry of one reconciliation, from its assets and the bytes on disk."""
    obs = (events["pbp_obs"], events["shift_obs"])
    return {
        "game_id": events["game_id"],
        "pbp_obs": obs[0],
        "shift_obs": obs[1],
        "game_date": events["game_date"],
        "status": events["status"],
        "checked_at": events["checked_at"],
        "file": events_path.name,
        "sha256": sha256_file(events_path),
        "shifts_file": shifts_path.name,
        "shifts_sha256": sha256_file(shifts_path),
    }


def add_game(
    index: Mapping[str, Any] | None,
    assets: tuple[Path, Path],
    events: Mapping[str, Any],
    release: Release,
) -> dict[str, Any]:
    """Return the index of the release with the asset of ``events`` added.

    The release keeps every read of every game. An entry with the same reconciliation stops the
    run, because that asset is already listed. The date range covers every listed game.
    """
    if index is None:
        games: list[dict[str, Any]] = []
    else:
        check_index(index)
        if index["season"] != release.season:
            raise HockeyModelError(
                f"pbp-index: the index is for season {index['season']}, not {release.season}; "
                "pass the index of the same release"
            )
        games = list(index["games"])
        read = (events["pbp_obs"], events["shift_obs"])
        listed = [(game["pbp_obs"], game["shift_obs"]) for game in games]
        if any(
            game["game_id"] == events["game_id"] and obs == read
            for game, obs in zip(games, listed, strict=True)
        ):
            raise HockeyModelError(
                f"pbp-index: season {release.season} already lists the reconciliation {read} of "
                f"game {events['game_id']}; an asset is published once"
            )
    games.append(index_entry(events, *assets))
    if len(games) * ASSETS_PER_READ + 1 > MAX_RELEASE_ASSETS:
        raise HockeyModelError(
            f"pbp-index: season {release.season} would list {len(games)} reads, and one release "
            f"holds at most {(MAX_RELEASE_ASSETS - 1) // ASSETS_PER_READ}; split the season into "
            "a second release"
        )
    games.sort(
        key=lambda game: (game["game_date"], game["game_id"], game["pbp_obs"], game["shift_obs"])
    )
    dates = [game["game_date"] for game in games]
    result = {
        "schema_version": SCHEMA_VERSION,
        "season": release.season,
        "generated_at": release.generated_at,
        "first_game_date": dates[0],
        "last_game_date": dates[-1],
        "games": games,
        "withheld": [
            {"game_id": game_id, "failed_checks": list(checks)}
            for game_id, checks in release.withheld
        ],
    }
    check_index(result)
    return result


def write_index(
    assets: tuple[Path, Path],
    release: Release,
    existing: Path | None,
    out: Path,
) -> tuple[int, str]:
    """Write the index of the release with the game of ``assets`` added.

    Return the number of listed games and the file name of the added asset.
    """
    index = read_json_object(existing, "pbp-index", "index") if existing is not None else None
    payloads = require_valid(*assets)
    _require_release(assets, payloads, release)
    result = add_game(index, assets, payloads[0], release)
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return len(result["games"]), assets[0].name


def asset_paths(asset: GameAsset, out_dir: Path) -> tuple[Path, Path]:
    """Return the two paths that one game read is written to."""
    return (
        out_dir / asset_name(asset.season, asset.game_id, asset.obs, shifts=False),
        out_dir / asset_name(asset.season, asset.game_id, asset.obs, shifts=True),
    )
