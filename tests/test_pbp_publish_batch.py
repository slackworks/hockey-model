"""Tests for ``pbp-publish``: many games of one season in one run, one index write (#393)."""

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from seeding import add_game as seed_game

import hockey_model.store_cli_batch as batch_module
from hockey_model import cli
from hockey_model.pbp_export import asset_name
from hockey_model.pbp_index import uploads_of, write_index
from hockey_model.store.db import connect
from hockey_model.types import HockeyModelError

SEASON = 20252026
GAMES = (2025020709, 2025020710, 2025020711)
CHECKED = "2026-01-25T01:00:00.000000+00:00"
INDEX = f"index-pbp-{SEASON}.json"


def _observed(connection, game: int, obs: int, status: str) -> None:
    """Give one game a play-by-play read, a shift read, and a reconciliation status."""
    connection.execute(
        "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
        " VALUES (?, 'nhl_pbp', 'u', ?, ?, 'ok', 'p'),"
        " (?, 'nhl_shifts', 'u', ?, ?, 'ok', 'p')",
        (obs, str(game), CHECKED, obs + 1, str(game), CHECKED),
    )
    connection.execute(
        "INSERT INTO event_status VALUES (?, ?, ?, ?, ?, '[]')",
        (game, obs, obs + 1, status, CHECKED),
    )


def _store(tmp_path: Path, games: dict[int, str | None] | None = None) -> Path:
    """Write a store that holds ``games``, and the status of each one that a value names.

    A game with no value holds no reconciliation status, so the export refuses it.
    """
    wanted = games if games is not None else dict.fromkeys(GAMES, "reconciled")
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        for number, (game, status) in enumerate(wanted.items()):
            seed_game(connection, game, f"2026-01-{10 + number:02d}T01:00:00+00:00")
            if status is not None:
                _observed(connection, game, 2 * number + 1, status)
        connection.commit()
    finally:
        connection.close()
    return path


def _publish_args(store: Path, tmp_path: Path, *flags: str, out: Path | None = None) -> list[str]:
    return [
        "pbp-publish",
        "--db",
        str(store),
        *flags,
        "--out-dir",
        str(tmp_path / "assets"),
        "--out",
        str(out if out is not None else tmp_path / "assets" / INDEX),
    ]


def _index_of(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "assets" / INDEX).read_text(encoding="utf-8"))


def _fillers(count: int) -> str:
    """Return a release asset list that holds ``count`` other assets, one name per line."""
    return "".join(f"filler-{number}.zip\n" for number in range(count))


def _count_writes(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record each call of the index write, and let the real one run."""
    calls: list[Path] = []

    def counted(reads, release, existing, out):  # noqa: ANN001, ANN202
        calls.append(out)
        return write_index(reads, release, existing, out)

    monkeypatch.setattr(batch_module, "write_index", counted)
    return calls


def test_the_run_writes_the_index_once_and_it_lists_every_game(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One index write holds every game of the run, which is the point of the batch (#393)."""
    store = _store(tmp_path)
    calls = _count_writes(monkeypatch)
    assert cli.main(_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON))) == 0
    assert len(calls) == 1, calls
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] == list(GAMES)
    assert (len(calls), printed["games"], printed["failed"]) == (1, len(GAMES), [])
    index = _index_of(tmp_path)
    assert [game["game_id"] for game in index["games"]] == list(GAMES)
    assert [game["file"] for game in index["games"]] == [
        asset_name(SEASON, game, (2 * number + 1, 2 * number + 2), shifts=False)
        for number, game in enumerate(GAMES)
    ]


def test_all_games_skips_the_games_that_the_season_has_not_finished(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run in the middle of a season must exit 0, because the rest of the season is withheld.

    An unplayed game holds no status, and a finished game is ``incomplete`` until store reconcile
    passes it. The export refuses both, so ``--all-games`` must not select them: a flag that
    exits 1 on a healthy store makes a real export failure look the same.
    """
    games = {GAMES[0]: "reconciled", GAMES[1]: None, GAMES[2]: "incomplete"}
    store = _store(tmp_path, games)
    assert cli.main(_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON))) == 0
    printed = json.loads(capsys.readouterr().out)
    assert (printed["published"], printed["failed"]) == ([GAMES[0]], [])
    index = _index_of(tmp_path)
    assert [game["game_id"] for game in index["games"]] == [GAMES[0]]
    assert [game["game_id"] for game in index["withheld"]] == [GAMES[1], GAMES[2]]


def test_a_damaged_store_row_fails_only_its_own_game(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A TypeError from an export must not lose the games that the same run published.

    A skater list that holds a JSON scalar parses and then fails in the export, which is the
    fault that a catch of the named error types alone would miss. It must name its game and
    leave every other game of the run in the index.
    """
    store = _store(tmp_path)
    # The second game holds an observation pair of 3-4, which _observed writes.
    damaged = (
        "INSERT INTO stints (game_id, pbp_obs, shift_obs, stint, period, start_second,"
        " end_second, home_skaters, away_skaters, home_goalies, away_goalies)"
        " VALUES (?, 3, 4, 1, 1, 0, 30, '5', '[11, 12]', '[]', '[21]')"
    )
    connection = connect(store)
    try:
        connection.execute(damaged, (GAMES[1],))
        connection.commit()
    finally:
        connection.close()
    assert cli.main(_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON))) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] == [GAMES[0], GAMES[2]]
    assert [item["game_id"] for item in printed["failed"]] == [GAMES[1]]
    assert "TypeError" in printed["failed"][0]["reason"]
    assert [game["game_id"] for game in _index_of(tmp_path)["games"]] == [GAMES[0], GAMES[2]]


def test_a_failed_game_is_named_before_the_index_write_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cap check can refuse the run after the export, so the log names a failed game first."""
    store = _store(tmp_path, {GAMES[0]: "reconciled", GAMES[1]: "reconciled"})
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n2025020799\n", encoding="utf-8")
    release = tmp_path / "release.txt"
    release.write_text(_fillers(1000), encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing), "--season", str(SEASON))
    args += ["--release-list", str(release)]
    assert cli.main(args) == 2
    error = capsys.readouterr().err
    assert "game 2025020799 failed: read the game before its export" in error
    assert "One release holds at most" in error


def test_a_run_that_publishes_no_game_writes_no_index(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every named game failed, so the index has no entry to add and the run writes none."""
    store = _store(tmp_path, {GAMES[0]: None, GAMES[1]: None})
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n{GAMES[1]}\n", encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing))
    assert cli.main(args) == 2
    error = capsys.readouterr().err
    assert "publishes none of the 2 game(s)" in error
    assert f"game {GAMES[1]}: has no reconciliation status" in error
    assert not (tmp_path / "assets" / INDEX).exists()


def test_a_run_that_publishes_the_games_of_two_seasons_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One release holds one season, so two seasons in one index would break the tag."""
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        seed_game(connection, GAMES[0], "2026-01-10T01:00:00+00:00")
        seed_game(connection, GAMES[1], "2026-01-11T01:00:00+00:00", season=20242025)
        _observed(connection, GAMES[0], 1, "reconciled")
        _observed(connection, GAMES[1], 3, "reconciled")
        connection.commit()
    finally:
        connection.close()
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n{GAMES[1]}\n", encoding="utf-8")
    args = _publish_args(path, tmp_path, "--games-file", str(listing))
    assert cli.main(args) != 0
    assert "hold 2 seasons (20242025, 20252026)" in capsys.readouterr().err
    assert not (tmp_path / "assets" / INDEX).exists()


def test_the_games_file_publishes_the_games_that_it_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file names a subset of the season, and a blank line and a comment are skipped."""
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"# the games of this run\n\n{GAMES[2]}\n{GAMES[0]}\n", encoding="utf-8")
    calls = _count_writes(monkeypatch)
    args = _publish_args(store, tmp_path, "--games-file", str(listing))
    assert cli.main(args) == 0
    assert len(calls) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] == [GAMES[2], GAMES[0]]
    assert printed["season"] == SEASON


@settings(max_examples=25, deadline=None)
@given(st.integers(10**9, 10**10 - 1))
def test_a_game_id_that_the_batch_keeps_is_the_one_that_the_file_names(
    tmp_path_factory: pytest.TempPathFactory, game_id: int
) -> None:
    """A game id that the batch keeps names that same game, so a valid id never narrows."""
    listing = tmp_path_factory.mktemp("ids") / "games.txt"
    listing.write_text(f"{game_id}\n", encoding="utf-8")
    assert batch_module._games_file(listing) == [game_id]


@settings(max_examples=25, deadline=None)
@given(st.lists(st.integers(10**9, 10**10 - 1), min_size=1, max_size=8))
def test_a_game_that_the_file_names_twice_is_kept_one_time(
    tmp_path_factory: pytest.TempPathFactory, games: list[int]
) -> None:
    """A repeated id reads one game, so the run keeps it once and keeps the order of the file."""
    listing = tmp_path_factory.mktemp("repeat") / "games.txt"
    listing.write_text("".join(f"{game}\n" for game in games), encoding="utf-8")
    args = argparse.Namespace(all_games=False, games_file=listing, game=None)
    assert batch_module._wanted(args, None) == list(dict.fromkeys(games))


def test_a_games_file_line_that_starts_with_zero_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A leading zero passes the ten-digit shape and names a different game after int()."""
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n0123456789\n", encoding="utf-8")
    assert cli.main(_publish_args(store, tmp_path, "--games-file", str(listing))) != 0
    assert "line 2 is '0123456789', which starts with 0" in capsys.readouterr().err


def test_the_cap_count_of_a_release_never_drops_as_a_name_is_added() -> None:
    """A name on the release adds no slot, so holding one more name never counts more uploads."""
    written = {"a.json", "b.json", "c.json"}
    index_name = "index.json"
    held = ["x.json"]
    more = [*held, "a.json"]
    assert uploads_of(written, more, index_name) <= uploads_of(written, held, index_name)


def test_a_games_file_line_that_is_not_a_game_id_names_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\nGAME-ONE\n", encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing))
    assert cli.main(args) != 0
    assert "line 2 is 'GAME-ONE', which is not a ten-digit NHL game id" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "holds no game id"),
        ("# only a heading\n", "holds no game id"),
    ],
)
def test_a_games_file_with_no_game_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, message: str
) -> None:
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(text, encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing))
    assert cli.main(args) != 0
    assert message in capsys.readouterr().err


def test_a_games_file_that_cannot_be_read_names_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.txt"
    args = _publish_args(_store(tmp_path), tmp_path, "--games-file", str(missing))
    assert cli.main(args) != 0
    assert f"cannot read the game list {missing}" in capsys.readouterr().err


def test_a_game_that_the_store_does_not_hold_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The export names the missing game, and the run keeps the games that the store holds."""
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n2025020799\n", encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing))
    assert cli.main(args) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] == [GAMES[0]]
    assert [item["game_id"] for item in printed["failed"]] == [2025020799]


def test_the_two_game_flags_are_refused_together(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--all-games already names every game of the season, so a file adds nothing to it."""
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n", encoding="utf-8")
    args = [
        *_publish_args(store, tmp_path, "--all-games", "--games-file", str(listing)),
        "--season",
        str(SEASON),
    ]
    assert cli.main(args) == 2
    assert "--games-file: not allowed with argument --all-games" in capsys.readouterr().err
    assert not (tmp_path / "assets" / INDEX).exists()


def test_a_season_with_no_publishable_game_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A season that the store does not hold, and a season that has not started, both refuse."""
    store = _store(tmp_path)
    args = _publish_args(store, tmp_path, "--all-games", "--season", "20242025")
    assert cli.main(args) != 0
    assert "the store holds no publishable game of season 20242025" in capsys.readouterr().err


def test_a_season_flag_that_names_another_season_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--season names the release tag of the run, so a wrong value must stop it."""
    store = _store(tmp_path)
    listing = tmp_path / "games.txt"
    listing.write_text(f"{GAMES[0]}\n", encoding="utf-8")
    args = _publish_args(store, tmp_path, "--games-file", str(listing), "--season", "20242025")
    assert cli.main(args) != 0
    assert f"are of season {SEASON}, not 20242025" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (OSError("disk is full"), "OSError: disk is full"),
        (OSError(), "OSError"),
        (
            HockeyModelError(
                "pbp-export: the store holds no game 2025020799; read the game before its export"
            ),
            "read the game before its export",
        ),
        (
            HockeyModelError("pbp-export: game 2025020799 has no reconciliation status"),
            "has no reconciliation status",
        ),
        (
            HockeyModelError("pbp-publish: cannot read the game list games.txt: gone"),
            "cannot read the game list games.txt: gone",
        ),
    ],
)
def test_a_failure_reason_names_the_game_once(exc: Exception, reason: str) -> None:
    """The payload names the game beside the reason, so the reason drops the export's own prefix."""
    assert batch_module._reason(exc, 2025020799) == reason


def test_a_release_list_that_cannot_be_read_names_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cap check counts the assets of the release, so it stops when it cannot read the list."""
    args = [*_publish_args(_store(tmp_path), tmp_path, "--all-games"), "--season", str(SEASON)]
    args += ["--release-list", str(tmp_path / "missing.txt")]
    assert cli.main(args) != 0
    assert f"cannot read the release asset list {tmp_path / 'missing.txt'}" in (
        capsys.readouterr().err
    )


def test_the_run_needs_one_of_the_two_game_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _publish_args(_store(tmp_path), tmp_path)
    assert cli.main(args) != 0
    assert "name the games with --all-games" in capsys.readouterr().err


def test_the_all_games_flag_needs_the_season(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _publish_args(_store(tmp_path), tmp_path, "--all-games")
    assert cli.main(args) != 0
    assert "--all-games needs --season" in capsys.readouterr().err


def test_the_run_adds_its_entries_to_the_index_of_the_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A release that lists an earlier game keeps that entry, and the run adds the rest."""
    listed = tmp_path / "existing.json"
    other = 2025020100
    listed.write_text(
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
    store = _store(tmp_path, {GAMES[0]: "reconciled", GAMES[1]: "reconciled"})
    out = tmp_path / "assets" / INDEX
    listing = tmp_path / "release-now.txt"
    listing.write_text(
        "\n".join(
            (
                asset_name(SEASON, other, (7, 8), shifts=False),
                asset_name(SEASON, other, (7, 8), shifts=True),
                INDEX,
            )
        )
        + "\n",
        encoding="utf-8",
    )
    args = [
        *_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON), out=out),
        "--existing",
        str(listed),
        "--release-list",
        str(listing),
    ]
    assert cli.main(args) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["games"] == 3
    index = _index_of(tmp_path)
    assert [game["game_id"] for game in index["games"]] == [other, *GAMES[:2]]


def test_the_run_counts_the_assets_that_the_release_lacks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cap counts the assets that this run adds, so a name on the release adds no slot."""
    store = _store(tmp_path, {GAMES[0]: "reconciled", GAMES[1]: "reconciled"})
    listing = tmp_path / "assets-now.txt"
    listing.write_text(
        "\n".join(
            (
                asset_name(SEASON, GAMES[0], (1, 2), shifts=False),
                INDEX,
            )
        )
        + "\n",
        encoding="utf-8",
    )
    # The release holds 997 other assets, and this run adds three: the shifts asset of the first
    # game and both assets of the second. The list names the two assets that are up, and the
    # count comes from it.
    listing.write_text(_fillers(995) + listing.read_text(encoding="utf-8"), encoding="utf-8")
    args = [
        *_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON)),
        "--release-list",
        str(listing),
    ]
    assert cli.main(args) == 0, capsys.readouterr().err


def test_the_run_refuses_a_release_that_the_new_assets_would_fill_past_the_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cap counts every asset that the release gains, so the whole run stops at one check."""
    store = _store(tmp_path)
    listing = tmp_path / "release-now.txt"
    # Three games make six data assets and one index, and 994 + 7 is past the cap of 1,000.
    listing.write_text(_fillers(994), encoding="utf-8")
    args = [
        *_publish_args(store, tmp_path, "--all-games", "--season", str(SEASON)),
        "--release-list",
        str(listing),
    ]
    assert cli.main(args) != 0, capsys.readouterr().out
    assert not (tmp_path / "assets" / INDEX).exists()
    assert "holds 994 assets, and this run adds 7" in capsys.readouterr().err
    listing.write_text(_fillers(993), encoding="utf-8")
    assert cli.main(args) == 0, capsys.readouterr().err


def test_the_game_flag_publishes_one_game(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    args = _publish_args(store, tmp_path, "--game", str(GAMES[1]))
    assert cli.main(args) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] == [GAMES[1]]


def test_the_three_game_flags_are_refused_together(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        *_publish_args(_store(tmp_path), tmp_path, "--all-games", "--game", str(GAMES[0])),
        "--season",
        str(SEASON),
    ]
    assert cli.main(args) == 2
    assert "--game: not allowed with argument --all-games" in capsys.readouterr().err


def test_a_caller_that_forgets_the_game_flags_is_refused(tmp_path: Path) -> None:
    """The parser holds the three flags apart, so the handler still names a run with none."""
    args = argparse.Namespace(
        all_games=False,
        games_file=None,
        game=None,
        db=str(_store(tmp_path)),
        season=None,
        out_dir=tmp_path / "assets",
        existing=None,
        release_assets=0,
        release_list=None,
        out=tmp_path / "assets" / INDEX,
    )
    with pytest.raises(HockeyModelError, match="name the games with --all-games"):
        batch_module.pbp_publish_command(args)


def test_the_command_is_a_long_one_because_a_season_takes_time() -> None:
    from hockey_model.store_cli import _LONG_COMMANDS

    assert "pbp-publish" in _LONG_COMMANDS
