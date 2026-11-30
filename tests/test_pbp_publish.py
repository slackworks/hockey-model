"""Tests for the publish-pbp.sh script, with fake `gh` on PATH (#332)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from mutation_copy import require_path
from report_script_support import REAL_UV, SCRIPTS, _calls, _env, _run
from seeding import add_game as seed_game

from hockey_model.pbp_export import asset_name
from hockey_model.store.db import connect

require_path(SCRIPTS)

SEASON = 20252026
GAME = 2025020709
TAG = f"pbp-{SEASON}"
# The pair that the store assigns to the play-by-play read and the shift read of one game.
OBS = (1, 2)
CHECKED = "2026-01-25T01:00:00.000000+00:00"
INDEX = f"index-pbp-{SEASON}.json"


PLAYED = "2026-01-10T01:00:00+00:00"


def _store(
    tmp_path: Path,
    game: int = GAME,
    obs: tuple[int, int] = OBS,
    played: str = PLAYED,
    checked: str = CHECKED,
    status: str = "reconciled",
) -> Path:
    """Write a store that holds one publishable game, and return its path."""
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        seed_game(connection, game, played, home="EDM", away="LAK")
        connection.execute(
            "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
            " VALUES (?, 'nhl_pbp', 'u', ?, ?, 'ok', 'p'),"
            " (?, 'nhl_shifts', 'u', ?, ?, 'ok', 'p')",
            (obs[0], str(game), CHECKED, obs[1], str(game), CHECKED),
        )
        connection.execute(
            "INSERT INTO event_status VALUES (?, ?, ?, ?, ?, '[]')",
            (game, obs[0], obs[1], status, checked),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def _publish(
    fakes: Path,
    tmp_path: Path,
    *,
    game: int = GAME,
    faults: dict[str, str] | None = None,
    **extra: str,
) -> subprocess.CompletedProcess[str]:
    """Run the script for one game. ``faults`` sets the fake variables of a failure test."""
    args = (
        "--db",
        str(tmp_path / "store.db"),
        "--season",
        str(SEASON),
        "--game",
        str(game),
        "--assets",
        str(tmp_path / "assets"),
    )
    env = _env(fakes, tmp_path, **extra)
    env.update(faults or {})
    return _run("publish-pbp.sh", env, *args)


def _with_store(
    fakes: Path,
    tmp_path: Path,
    *,
    game: int = GAME,
    obs: tuple[int, int] = OBS,
    played: str = PLAYED,
    status: str = "reconciled",
    checked: str = CHECKED,
    faults: dict[str, str] | None = None,
    **extra: str,
) -> subprocess.CompletedProcess[str]:
    """Run the script against a store that holds the game of the test."""
    _store(tmp_path, game, obs, played, checked=checked, status=status)
    return _publish(fakes, tmp_path, game=game, faults=faults, **extra)


def test_publish_creates_the_release_with_both_assets_and_the_index(
    fakes: Path, tmp_path: Path
) -> None:
    result = _with_store(fakes, tmp_path)
    assert result.returncode == 0, result.stderr
    create = [line for line in _calls(tmp_path) if line.startswith("gh release create")]
    assert create and f" {TAG} " in create[0]
    events = asset_name(SEASON, GAME, OBS, shifts=False)
    assert events in create[0] and asset_name(SEASON, GAME, OBS, shifts=True) in create[0]
    assert f"/{INDEX}" in create[0]
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


def test_only_the_release_calls_see_the_write_token(fakes: Path, tmp_path: Path) -> None:
    """The export and the index commands must never hold the write token (#313)."""
    log = tmp_path / "env.log"
    result = _with_store(fakes, tmp_path, FAKE_ENV_LOG=str(log), GH_TOKEN="a-token")
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    uv_calls = [line for line in lines if line.startswith("uv ")]
    # One run exports every game and writes the index, so one command holds the whole export.
    assert len(uv_calls) == 1, uv_calls
    assert all(" GH_TOKEN=unset " in line for line in uv_calls), uv_calls
    gh_calls = [line for line in lines if line.startswith("gh ")]
    assert gh_calls and all(" GH_TOKEN=a-token " in line for line in gh_calls), gh_calls


def test_publish_refuses_a_game_that_the_store_cannot_publish(fakes: Path, tmp_path: Path) -> None:
    """A game with no reconciliation writes no asset, and nothing reaches the release."""
    _store(tmp_path)
    connection = connect(tmp_path / "store.db")
    connection.execute("DELETE FROM event_status")
    connection.commit()
    connection.close()
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert "has no reconciliation status" in result.stderr
    # The read of the release comes first, and nothing is written to it.
    assert not any(line.startswith("gh release create") for line in _calls(tmp_path))
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


def _season_store(tmp_path: Path, games: tuple[int, ...]) -> Path:
    """Write a store that holds every game of ``games``, each with a reconciliation status."""
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        for number, game in enumerate(games):
            seed_game(connection, game, f"2026-01-{10 + number:02d}T01:00:00+00:00")
            obs = (2 * number + 1, 2 * number + 2)
            connection.execute(
                "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
                " VALUES (?, 'nhl_pbp', 'u', ?, ?, 'ok', 'p'),"
                " (?, 'nhl_shifts', 'u', ?, ?, 'ok', 'p')",
                (obs[0], str(game), CHECKED, obs[1], str(game), CHECKED),
            )
            connection.execute(
                "INSERT INTO event_status VALUES (?, ?, ?, 'reconciled', ?, '[]')",
                (game, obs[0], obs[1], CHECKED),
            )
        connection.commit()
    finally:
        connection.close()
    return path


def _first_assets(fakes: Path, tmp_path: Path) -> Path:
    """Publish once into a directory of its own, and return the assets directory it wrote."""
    published = _with_store(fakes, tmp_path / "first")
    assert published.returncode == 0, published.stderr
    return Path(tmp_path / "first" / "assets")


def _other_index(target: Path) -> str:
    """Write an index that lists another game of the season, and return its name.

    The index of a release that holds an earlier game lists that game, so a test that needs an
    index and no entry for its own game cannot use an empty one: the schema requires one entry.
    """
    other = GAME - 4
    (target / INDEX).write_text(
        json.dumps(
            {
                "schema_version": 2,
                "season": SEASON,
                "generated_at": CHECKED,
                "first_game_date": "2026-01-05",
                "last_game_date": "2026-01-05",
                "games": [
                    {
                        "game_id": other,
                        "pbp_obs": 7,
                        "shift_obs": 8,
                        "game_date": "2026-01-05",
                        "status": "reconciled",
                        "checked_at": CHECKED,
                        "file": asset_name(SEASON, other, (7, 8), shifts=False),
                        "sha256": "0" * 64,
                        "shifts_file": asset_name(SEASON, other, (7, 8), shifts=True),
                        "shifts_sha256": "1" * 64,
                    }
                ],
                "withheld": [],
            }
        ),
        encoding="utf-8",
    )
    return INDEX


def _copy(names: tuple[str, ...], source: Path, target: Path) -> str:
    """Copy the named files of ``source`` into ``target``, and return the names on one line."""
    target.mkdir()
    for name in names:
        shutil.copy(source / name, target / name)
    return "\n".join(sorted(path.name for path in target.iterdir()))


def test_publish_uploads_only_the_files_that_the_release_lacks(fakes: Path, tmp_path: Path) -> None:
    """A run that failed at the shifts upload finds the events asset and uploads the other two."""
    assets = _first_assets(fakes, tmp_path)
    remote = tmp_path / "remote"
    remote.mkdir()
    events = asset_name(SEASON, GAME, OBS, shifts=False)
    shutil.copy(assets / events, remote / events)
    listed = "\n".join((_other_index(remote), events))
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 0, result.stderr
    upload = [line for line in _calls(tmp_path) if line.startswith("gh release upload")]
    # The events asset is on the release with the bytes of this read, and the shifts asset and
    # the index are not.
    assert len(upload) == 2, upload
    assert any(asset_name(SEASON, GAME, OBS, shifts=True) in line for line in upload), upload
    assert any(f"/{INDEX} --clobber" in line for line in upload), upload
    assert any("same bytes; skipped" in line for line in result.stderr.splitlines())


def test_publish_is_idempotent_for_a_read_that_the_index_already_lists(
    fakes: Path, tmp_path: Path
) -> None:
    """A retry that finds its own index entry uploads nothing and passes."""
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
        ),
        assets,
        tmp_path / "remote",
    )
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 0, result.stderr
    # Both assets are on the release with the bytes of this read, so the run uploads nothing and
    # the index it writes is the index that the release holds.
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


def test_publish_of_a_settled_game_replaces_its_entry_in_the_index(
    fakes: Path, tmp_path: Path
) -> None:
    """The store makes the status and its time again on one pair, and the index carries both."""
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
        ),
        assets,
        tmp_path / "remote",
    )
    settled = "2026-01-26T02:00:00.000000+00:00"
    result = _with_store(
        fakes,
        tmp_path,
        status="provisional",
        checked=settled,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 0, result.stderr
    index = json.loads((tmp_path / "assets" / INDEX).read_text(encoding="utf-8"))
    assert [(game["status"], game["checked_at"]) for game in index["games"]] == [
        ("provisional", settled)
    ]
    # The bytes and the name of the two data assets are the same, so only the index goes up.
    upload = [line for line in _calls(tmp_path) if line.startswith("gh release upload")]
    assert len(upload) == 1, upload
    assert f"/{INDEX} --clobber" in upload[0], upload


def test_publish_adds_a_game_to_the_index_of_the_release(fakes: Path, tmp_path: Path) -> None:
    """A season release keeps every game, so the index of the first game gains the second."""
    second = GAME + 1
    second_obs = (3, 4)
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
        ),
        assets,
        tmp_path / "remote",
    )
    result = _with_store(
        fakes,
        tmp_path / "second",
        game=second,
        obs=second_obs,
        played="2026-01-12T01:00:00+00:00",
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 0, result.stderr
    index = json.loads((tmp_path / "second" / "assets" / INDEX).read_text(encoding="utf-8"))
    assert [(game["game_id"], game["pbp_obs"]) for game in index["games"]] == [
        (GAME, OBS[0]),
        (second, second_obs[0]),
    ]


def test_publish_of_another_game_moves_a_listed_game_to_withheld(
    fakes: Path, tmp_path: Path
) -> None:
    """The store's newest status wins over a listed entry, and the assets of the game stay up.

    The release lists game 2025020709 as reconciled. The store then turns that game to
    ``incomplete`` and a publish of the next game runs. The index drops the entry of the listed
    game and names it under ``withheld``, and the upload sends only the next game's assets.
    """
    second = GAME + 1
    second_obs = (3, 4)
    store = tmp_path / "second"
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
        ),
        assets,
        tmp_path / "remote",
    )
    _store(store, status="incomplete")
    _store(store, game=second, obs=second_obs, played="2026-01-12T01:00:00+00:00")
    result = _publish(
        fakes,
        store,
        game=second,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 0, result.stderr
    index = json.loads((store / "assets" / INDEX).read_text(encoding="utf-8"))
    assert [game["game_id"] for game in index["games"]] == [second]
    assert index["withheld"] == [{"game_id": GAME, "failed_checks": []}]
    # The listed game keeps its two assets, and this run uploads only the index and the next game.
    uploads = [line for line in _calls(store) if line.startswith("gh release upload")]
    assert len(uploads) == 3, uploads
    assert not any(asset_name(SEASON, GAME, OBS, shifts=False) in line for line in uploads)


def test_publish_refuses_a_release_lookup_that_failed(fakes: Path, tmp_path: Path) -> None:
    """A token that cannot read the repository is not a missing release, so nothing is created."""
    result = _with_store(fakes, tmp_path, FAKE_GH_FAIL="1")
    assert result.returncode == 1
    assert f"the release lookup for {TAG} failed" in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(line.startswith("gh release create") for line in _calls(tmp_path))


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_DOWNLOAD_FAIL": "1"}, f"cannot download {INDEX} from {TAG}"),
        ({"FAKE_DOWNLOAD_EMPTY": "1"}, f"the download of {INDEX} from {TAG} is empty"),
    ],
)
def test_a_failed_index_download_names_the_index_and_uploads_nothing(
    fakes: Path, tmp_path: Path, env: dict[str, str], message: str
) -> None:
    """The index of an earlier game is the base of this one, so a failed read stops the run."""
    _store(tmp_path)
    result = _publish(fakes, tmp_path, faults=env, FAKE_RELEASES=f"{TAG}\n", FAKE_ASSETS=INDEX)
    assert result.returncode == 1
    assert message in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_ASSET_DOWNLOAD_FAIL": "-1-2.json"}, "cannot download"),
        ({"FAKE_ASSET_DOWNLOAD_EMPTY": "-1-2.json"}, "is empty"),
    ],
)
def test_a_failed_asset_download_is_not_read_as_different_bytes(
    fakes: Path, tmp_path: Path, env: dict[str, str], message: str
) -> None:
    """A failed compare leaves the bytes unknown, so it never reports a replaced asset."""
    remote = tmp_path / "remote"
    remote.mkdir()
    events = asset_name(SEASON, GAME, OBS, shifts=False)
    shifts = asset_name(SEASON, GAME, OBS, shifts=True)
    (remote / events).write_text("{}\n", encoding="utf-8")
    (remote / shifts).write_text("{}\n", encoding="utf-8")
    index_name = _other_index(remote)
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=f"{index_name}\n{events}\n{shifts}",
        FAKE_REMOTE_DIR=str(remote),
        faults=env,
    )
    assert result.returncode == 1
    assert message in result.stderr
    assert "a published asset is never replaced" not in result.stderr
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


def _payload(**values: object) -> str:
    """Return a run payload that holds every field, so a test removes one field at a time."""
    full: dict[str, object] = {
        "season": SEASON,
        "published": [GAME],
        "failed": [],
        "games": 1,
        "file": INDEX,
        "files": ["a.json", "b.json"],
    }
    full.update(values)
    return json.dumps(full)


@pytest.mark.parametrize(
    ("printed", "message"),
    [
        ("{}", "the run printed no game count"),
        (json.dumps({"games": 1}), "the run printed no season"),
        (_payload(season=SEASON - 1), "published season 20252025, not 20252026"),
        (_payload(published=None), "the run printed no published list"),
    ],
)
def test_publish_refuses_a_run_payload_without_its_counts(
    fakes: Path, tmp_path: Path, printed: str, message: str
) -> None:
    """The script reads its counts from the run, so a payload without them stops it."""
    _store(tmp_path)
    result = _publish(fakes, tmp_path, FAKE_PBP_EXPORT=printed)
    assert result.returncode == 1
    assert message in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(
        line.startswith(("gh release upload", "gh release create")) for line in _calls(tmp_path)
    )


@pytest.mark.parametrize(
    ("printed", "message"),
    [
        (_payload(files=None), "the run printed no file list"),
        (_payload(files=[]), "the run published no game, so it wrote no file"),
        (_payload(files=["two\nnames.json"]), "a path that holds a newline"),
        (_payload(files=[3]), "a path that holds a newline"),
    ],
)
def test_publish_refuses_a_run_payload_without_a_file(
    fakes: Path, tmp_path: Path, printed: str, message: str
) -> None:
    """The upload list comes from the run, so a payload with no file stops the run."""
    _store(tmp_path)
    result = _publish(fakes, tmp_path, FAKE_PBP_EXPORT=printed)
    assert result.returncode == 1
    assert message in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(
        line.startswith(("gh release upload", "gh release create")) for line in _calls(tmp_path)
    )


def test_publish_stops_when_an_asset_is_on_the_release_with_other_bytes(
    fakes: Path, tmp_path: Path
) -> None:
    """A published asset is never replaced, so a different file under its name stops the run."""
    remote = tmp_path / "remote"
    remote.mkdir()
    events = asset_name(SEASON, GAME, OBS, shifts=False)
    (remote / events).write_text("{}\n", encoding="utf-8")
    index_name = _other_index(remote)
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=f"{index_name}\n{events}",
        FAKE_REMOTE_DIR=str(remote),
    )
    assert result.returncode == 1
    assert "a published asset is never replaced" in result.stderr
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


@pytest.mark.parametrize(
    ("flag", "value", "message"),
    [
        ("--season", "2025", "is not a season such as 20252026"),
        ("--game", "12", "is not a ten-digit NHL game id"),
        ("--db", "missing.db", "is not a file"),
    ],
)
def test_publish_refuses_a_bad_argument(
    fakes: Path, tmp_path: Path, flag: str, value: str, message: str
) -> None:
    _store(tmp_path)
    args = {
        "--db": str(tmp_path / "store.db"),
        "--season": str(SEASON),
        "--game": str(GAME),
        "--assets": str(tmp_path / "assets"),
    }
    args[flag] = value
    result = _run(
        "publish-pbp.sh",
        _env(fakes, tmp_path),
        *[word for pair in args.items() for word in pair],
    )
    assert result.returncode == 2
    assert message in result.stderr
    assert not any(line.startswith("gh ") for line in _calls(tmp_path))


def test_publish_refuses_a_missing_database_argument(fakes: Path, tmp_path: Path) -> None:
    result = _run("publish-pbp.sh", _env(fakes, tmp_path), "--season", str(SEASON))
    assert result.returncode == 2
    assert "--db, --season, and --assets are required" in result.stderr


def test_publish_help_states_the_release_and_its_index(fakes: Path, tmp_path: Path) -> None:
    result = _run("publish-pbp.sh", _env(fakes, tmp_path), "--help")
    assert result.returncode == 0
    assert "pbp-SEASON" in result.stdout
    assert "hockey-model-pbp-SEASON" in result.stdout


def test_publish_names_a_failed_upload_as_a_partial_update(fakes: Path, tmp_path: Path) -> None:
    result = _with_store(fakes, tmp_path, FAKE_RELEASES=f"{TAG}\n", FAKE_WRITE_FAIL="upload")
    assert result.returncode == 1
    assert "The release may be partly updated" in result.stderr


def test_publish_stops_before_a_draft_that_holds_the_tag(fakes: Path, tmp_path: Path) -> None:
    """GitHub answers 404 for the tag of a draft, so a create would fail on a tag that exists."""
    result = _with_store(fakes, tmp_path, FAKE_DRAFTS=TAG)
    assert result.returncode == 1
    assert f"a draft release for {TAG} exists; publish it or delete it" in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert "release create" not in _calls(tmp_path)


def test_publish_deletes_the_draft_that_a_failed_create_leaves(fakes: Path, tmp_path: Path) -> None:
    """A draft under the tag makes every retry fail, so the failed create removes it."""
    result = _with_store(fakes, tmp_path, FAKE_WRITE_FAIL="create", FAKE_DRAFT_AFTER_CREATE=TAG)
    assert result.returncode == 1
    assert "the creation of the release failed" in result.stderr
    assert f"deleted the draft of {TAG}" in result.stderr
    deletes = [call for call in _calls(tmp_path) if call.startswith("gh release delete")]
    assert deletes == [f"gh release delete {TAG} --yes"]


def test_publish_sends_a_whole_season_in_one_call_with_one_index_write(
    fakes: Path, tmp_path: Path
) -> None:
    """The point of the batch: every game of the season goes up, and the index is written once."""
    games = (GAME, GAME + 1, GAME + 2)
    _season_store(tmp_path, games)
    result = _run(
        "publish-pbp.sh",
        _env(fakes, tmp_path),
        "--db",
        str(tmp_path / "store.db"),
        "--season",
        str(SEASON),
        "--all-games",
        "--assets",
        str(tmp_path / "assets"),
    )
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    # One run exports every game behind one command, and one index write holds every entry.
    assert len([line for line in calls if line.startswith("uv ")]) == 1, calls
    index = json.loads((tmp_path / "assets" / INDEX).read_text(encoding="utf-8"))
    assert [game["game_id"] for game in index["games"]] == list(games)
    printed = json.loads(result.stdout)
    assert printed["published"] == list(games)
    assert printed["games"] == len(games)
    # One create carries every asset and the index, so a failed upload leaves no release.
    create = [line for line in calls if line.startswith("gh release create")]
    assert len(create) == 1, calls
    for number, game in enumerate(games):
        obs = (2 * number + 1, 2 * number + 2)
        assert asset_name(SEASON, game, obs, shifts=False) in create[0], create[0]
        assert asset_name(SEASON, game, obs, shifts=True) in create[0], create[0]
    assert f"/{INDEX}" in create[0]


def test_publish_adds_a_whole_season_to_the_release_of_an_earlier_game(
    fakes: Path, tmp_path: Path
) -> None:
    """The release holds one game, and one run adds the rest and uploads the index once."""
    games = (GAME, GAME + 1, GAME + 2)
    _season_store(tmp_path, games)
    # Publish the first game alone, then hand its release back as the one that the next run reads.
    first = _run(
        "publish-pbp.sh",
        _env(fakes, tmp_path),
        "--db",
        str(tmp_path / "store.db"),
        "--season",
        str(SEASON),
        "--game",
        str(GAME),
        "--assets",
        str(tmp_path / "first"),
    )
    assert first.returncode == 0, first.stderr
    remote = tmp_path / "remote"
    shutil.copytree(tmp_path / "first", remote, ignore=shutil.ignore_patterns("compare"))
    listed = "\n".join(sorted(path.name for path in remote.iterdir()))
    second = _run(
        "publish-pbp.sh",
        _env(
            fakes,
            tmp_path,
            FAKE_RELEASES=f"{TAG}\n",
            FAKE_ASSETS=listed,
            FAKE_REMOTE_DIR=str(remote),
        ),
        "--db",
        str(tmp_path / "store.db"),
        "--season",
        str(SEASON),
        "--all-games",
        "--assets",
        str(tmp_path / "second"),
    )
    assert second.returncode == 0, second.stderr
    uploads = [line for line in _calls(tmp_path) if line.startswith("gh release upload")]
    # The first game keeps its two assets, so the run adds the four assets of the next two games
    # and the index.
    assert len(uploads) == 5, uploads
    index_uploads = [line for line in uploads if f"/{INDEX} --clobber" in line]
    assert len(index_uploads) == 1, uploads
    index = json.loads((tmp_path / "second" / INDEX).read_text(encoding="utf-8"))
    assert [game["game_id"] for game in index["games"]] == list(games)


def test_a_failed_game_keeps_the_games_that_the_run_published(fakes: Path, tmp_path: Path) -> None:
    """The upload carries the games that passed and the index, and the run exits non-zero.

    The run names the games, because ``--all-games`` selects only the games that the season can
    publish: a game with no reconciliation status is withheld there, not failed.
    """
    games = (GAME, GAME + 1, GAME + 2)
    _season_store(tmp_path, games)
    connection = connect(tmp_path / "store.db")
    connection.execute("DELETE FROM event_status WHERE game_id = ?", (GAME + 1,))
    connection.commit()
    connection.close()
    listing = tmp_path / "games.txt"
    listing.write_text("".join(f"{game}\n" for game in games), encoding="utf-8")
    result = _run(
        "publish-pbp.sh",
        _env(fakes, tmp_path),
        "--db",
        str(tmp_path / "store.db"),
        "--season",
        str(SEASON),
        "--games-file",
        str(listing),
        "--assets",
        str(tmp_path / "assets"),
    )
    assert result.returncode == 1
    assert f"game {GAME + 1}: has no reconciliation status" in result.stderr
    assert f"published 2 game(s) of this run: [{GAME},{GAME + 2}]" in result.stderr
    index = json.loads((tmp_path / "assets" / INDEX).read_text(encoding="utf-8"))
    assert [game["game_id"] for game in index["games"]] == [GAME, GAME + 2]
    create = [line for line in _calls(tmp_path) if line.startswith("gh release create")]
    assert len(create) == 1, create
    assert asset_name(SEASON, GAME + 2, (5, 6), shifts=False) in create[0]
    assert asset_name(SEASON, GAME + 1, (3, 4), shifts=False) not in create[0]


def test_publish_writes_the_index_that_lists_the_game(fakes: Path, tmp_path: Path) -> None:
    """The index on disk names the asset that the release holds, with its hash."""
    result = _with_store(fakes, tmp_path)
    assert result.returncode == 0, result.stderr
    index = json.loads((tmp_path / "assets" / INDEX).read_text(encoding="utf-8"))
    assert index["season"] == SEASON
    assert [(game["game_id"], game["pbp_obs"]) for game in index["games"]] == [(GAME, OBS[0])]
    assert index["games"][0]["file"] == asset_name(SEASON, GAME, OBS, shifts=False)
    assert index["games"][0]["game_date"] == "2026-01-09"


def test_the_fake_uv_forwards_the_real_commands() -> None:
    """A skipped forward would leave the schema checks of these tests unrun."""
    assert REAL_UV, "uv is not on PATH, so the publish tests cannot run"


def test_publish_stops_when_the_release_holds_assets_but_no_index(
    fakes: Path, tmp_path: Path
) -> None:
    """gh deletes the old index before it uploads, so a missing index may have lost every entry."""
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
        ),
        assets,
        tmp_path / "remote",
    )
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 1
    assert f"holds play-by-play assets but no {INDEX}" in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(line.startswith("gh release upload") for line in _calls(tmp_path))


@pytest.mark.parametrize("on_release", ["both", "events", "index", "none"])
def test_publish_counts_the_assets_that_this_run_adds(
    fakes: Path, tmp_path: Path, on_release: str
) -> None:
    """The cap counts a name that the release lacks, so a replaced index is not counted twice.

    Each case passes only because the count of the run is at or below the cap that the run
    grants: the four cases add no asset, one asset, two assets, and three assets.
    """
    assets = _first_assets(fakes, tmp_path)
    remote = tmp_path / "remote"
    if on_release == "both":
        listed = _copy(
            (
                asset_name(SEASON, GAME, OBS, shifts=False),
                asset_name(SEASON, GAME, OBS, shifts=True),
                INDEX,
            ),
            assets,
            remote,
        )
    elif on_release == "events":
        remote.mkdir()
        events = asset_name(SEASON, GAME, OBS, shifts=False)
        shutil.copy(assets / events, remote / events)
        listed = "\n".join((_other_index(remote), events))
    elif on_release == "index":
        remote.mkdir()
        listed = _other_index(remote)
    else:
        remote.mkdir()
        listed = ""
    result = _with_store(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n" if on_release != "none" else "",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(remote),
    )
    assert result.returncode == 0, result.stderr
    printed = json.loads(result.stdout)
    # The run published its one game, and the cap check did not stop it.
    assert printed["published"] == [GAME]
    assert printed["failed"] == []


def test_publish_refuses_a_run_that_would_fill_the_release_past_the_cap(
    fakes: Path, tmp_path: Path
) -> None:
    """The cap covers the assets of the release and the files of this run, the index included."""
    assets = _first_assets(fakes, tmp_path)
    listed = _copy(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
        ),
        assets,
        tmp_path / "remote",
    )
    # The release holds three assets of the first game and 996 fillers, and this run adds the two
    # files of the next game. The index of the release is replaced, so it adds no slot.
    listed = "\n".join(
        (
            asset_name(SEASON, GAME, OBS, shifts=False),
            asset_name(SEASON, GAME, OBS, shifts=True),
            INDEX,
            *[f"filler-{number}.json" for number in range(996)],
        )
    )
    result = _with_store(
        fakes,
        tmp_path,
        game=GAME + 1,
        obs=(3, 4),
        played="2026-01-12T01:00:00+00:00",
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=listed,
        FAKE_REMOTE_DIR=str(tmp_path / "remote"),
    )
    assert result.returncode == 1
    assert "holds 999 assets, and this run adds 2" in result.stderr
    assert "Nothing was uploaded" in result.stderr
    assert not any(
        line.startswith(("gh release upload", "gh release create")) for line in _calls(tmp_path)
    )
