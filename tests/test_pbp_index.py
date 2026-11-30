"""Tests for the published contract of the play-by-play release: its schemas and its index."""

import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from seeding import add_game as seed_game
from seeding import utc

from hockey_model import cli
from hockey_model.pbp_export import SCHEMA_VERSION, GameAsset, asset_name
from hockey_model.pbp_index import (
    ASSETS_PER_READ,
    INDEX_SCHEMA_FILE,
    MAX_RELEASE_ASSETS,
    Checked,
    Release,
    add_games,
    asset_paths,
    check_index,
    index_entry,
    packaged_schema,
    read_json_object,
    require_valid,
    sha256_file,
    write_index,
)
from hockey_model.store.db import connect
from hockey_model.types import HockeyModelError

SEASON = 20252026
GAME = 2025020709
OTHER_GAME = 2025020710
GENERATED = utc("2026-11-29T12:00")
CHECKED = "2026-01-25T01:00:00.000000+00:00"
# The newest reconciliation check of a game. The status and the time live in the index, not the
# assets, because the store makes them again on every reconcile.
CHECK = Checked("reconciled", CHECKED)
OBS = (4, 5)
GENERATED_AT = "2026-11-29T12:00:00.000000+00:00"
# A run publishes one read into a release with no index: two data assets. Only the counts that a
# test names differ from this one, and the index of the release counts as one more asset.
UPLOADS = ASSETS_PER_READ


def _release(
    withheld: tuple[tuple[int, tuple[str, ...]], ...] = (),
    asset_count: int = 0,
    uploads: int = UPLOADS,
) -> Release:
    """Return the facts of one release, with default counts for a run that publishes one read."""
    return Release(
        season=SEASON,
        generated_at=GENERATED_AT,
        withheld=withheld,
        asset_count=asset_count,
        uploads=uploads,
    )


RELEASE = _release(((2025020711, ("situation",)),))


def _events(game_id: int = GAME, **fields: Any) -> dict[str, Any]:
    """Return an events asset that passes its schema. Pass a field to change it."""
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "events",
        "game_id": game_id,
        "season": SEASON,
        "game_date": "2026-01-09",
        "game_type": 2,
        "start_utc": "2026-01-10T01:00:00.000000+00:00",
        "home": "EDM",
        "away": "LAK",
        "source": "nhl_pbp",
        "source_obs_id": 4,
        "source_fetched_at": "2026-01-25T01:00:00.000000+00:00",
        "pbp_obs": 4,
        "shift_obs": 5,
        "events": [],
        "roster": [],
    }
    payload.update(fields)
    obs = (payload["pbp_obs"], payload["shift_obs"])
    payload.setdefault("shifts_file", asset_name(SEASON, payload["game_id"], obs, shifts=True))
    return payload


def _shifts(game_id: int = GAME, **fields: Any) -> dict[str, Any]:
    """Return a shifts asset that passes its schema. Pass a field to change it."""
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "shifts",
        "game_id": game_id,
        "season": SEASON,
        "game_date": "2026-01-09",
        "game_type": 2,
        "start_utc": "2026-01-10T01:00:00.000000+00:00",
        "home": "EDM",
        "away": "LAK",
        "source": "nhl_shifts",
        "source_obs_id": 5,
        "source_fetched_at": "2026-01-25T01:00:00.000000+00:00",
        "pbp_obs": 4,
        "shift_obs": 5,
        "shifts": [],
    }
    payload.update(fields)
    return payload


def _write(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


def _assets(tmp_path: Path, game_id: int = GAME, obs: tuple[int, int] = OBS) -> tuple[Path, Path]:
    """Write the two assets of one game into ``tmp_path``, under their published names."""
    first, second = asset_paths(GameAsset(game_id, SEASON, "2026-01-09", obs, {}, {}), tmp_path)
    pbp, shift = obs
    return (
        _write(first, _events(game_id, pbp_obs=pbp)),
        _write(second, _shifts(game_id, pbp_obs=pbp, shift_obs=shift)),
    )


def test_the_schemas_ship_beside_the_package() -> None:
    """The wheel holds the three files, so an installed copy validates against them."""
    assert packaged_schema(INDEX_SCHEMA_FILE)["title"] == (
        "Index of the play-by-play assets of one season"
    )


def test_the_events_asset_passes_its_schema(tmp_path: Path) -> None:
    events, shifts = _assets(tmp_path)
    assert require_valid(events, shifts) == (_events(), _shifts())


def test_an_asset_carries_the_start_time_that_the_index_orders_by(tmp_path: Path) -> None:
    """The shifts asset holds the same game facts as the events asset, so a consumer reads one."""
    events, shifts = _assets(tmp_path)
    published = require_valid(events, shifts)[1]
    assert (published["game_type"], published["start_utc"]) == (
        2,
        "2026-01-10T01:00:00.000000+00:00",
    )


def test_a_shifts_asset_without_the_start_time_is_refused(tmp_path: Path) -> None:
    events, shifts = _assets(tmp_path)
    _write(shifts, {key: value for key, value in _shifts().items() if key != "start_utc"})
    with pytest.raises(HockeyModelError, match="'start_utc' is a required property"):
        require_valid(events, shifts)


def test_an_asset_with_an_unknown_field_is_refused(tmp_path: Path) -> None:
    """additionalProperties is false, so a new field arrives with a schema change."""
    events, shifts = _assets(tmp_path)
    _write(events, {**_events(), "extra": 1})
    with pytest.raises(HockeyModelError, match="Additional properties are not allowed"):
        require_valid(events, shifts)


def test_the_two_assets_of_one_game_are_refused_when_the_game_differs(tmp_path: Path) -> None:
    events, _ = _assets(tmp_path)
    other = tmp_path / asset_name(SEASON, OTHER_GAME, OBS, shifts=True)
    _write(other, _shifts(OTHER_GAME))
    with pytest.raises(
        HockeyModelError, match=rf"is game {GAME}, read 4-5; .*is game {OTHER_GAME}"
    ):
        require_valid(events, other)


def test_a_renamed_asset_is_refused(tmp_path: Path) -> None:
    """The index names each asset from the game, so a renamed file would list a missing name."""
    events, shifts = _assets(tmp_path)
    renamed = shifts.rename(tmp_path / "shifts.json")
    with pytest.raises(HockeyModelError, match=f"rename it to {shifts.name}"):
        write_index(
            [((events, renamed), CHECK)], RELEASE, None, tmp_path / "index-pbp-20252026.json"
        )


def test_the_index_entry_names_both_files_and_their_hashes(tmp_path: Path) -> None:
    events, shifts = _assets(tmp_path)
    entry = index_entry(_events(), events, shifts, CHECK)
    assert entry == {
        "game_id": GAME,
        "pbp_obs": OBS[0],
        "shift_obs": OBS[1],
        "game_date": "2026-01-09",
        "status": "reconciled",
        "checked_at": "2026-01-25T01:00:00.000000+00:00",
        "file": events.name,
        "sha256": sha256_file(events),
        "shifts_file": shifts.name,
        "shifts_sha256": sha256_file(shifts),
    }


def test_a_pair_of_one_read_is_refused_when_its_shifts_file_is_renamed(
    tmp_path: Path,
) -> None:
    """The events asset names its shifts file, so the index refuses a file of another name."""
    events, shifts = _assets(tmp_path)
    renamed = shifts.rename(tmp_path / "shifts.json")
    with pytest.raises(HockeyModelError, match=f"rename it to {shifts.name}"):
        write_index(
            [((events, renamed), CHECK)], RELEASE, None, tmp_path / "index-pbp-20252026.json"
        )


def test_the_index_of_one_game_holds_the_date_range_and_the_withheld_games(tmp_path: Path) -> None:
    events, shifts = _assets(tmp_path)
    index = add_games(None, [((events, shifts), _events(), CHECK)], RELEASE)
    check_index(index)
    assert (index["first_game_date"], index["last_game_date"]) == ("2026-01-09", "2026-01-09")
    assert index["withheld"] == [{"game_id": 2025020711, "failed_checks": ["situation"]}]


def test_a_run_with_no_game_read_is_refused(tmp_path: Path) -> None:
    """The index takes its whole list from the run, so a run with no read has no entry to add."""
    with pytest.raises(HockeyModelError, match="the run names no game read to add"):
        write_index([], RELEASE, None, tmp_path / "index-pbp-20252026.json")
    assert not (tmp_path / "index-pbp-20252026.json").exists()


@settings(max_examples=20, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.dates(date(2025, 9, 1), date(2026, 6, 30)),
            st.integers(10**9, 9999999999),
        ),
        min_size=1,
        max_size=6,
        unique_by=lambda pair: pair[1],
    )
)
def test_the_index_lists_every_game_in_its_date_order(
    tmp_path_factory: pytest.TempPathFactory, games: list[tuple[date, int]]
) -> None:
    """The index orders by game date, so a consumer reads a season without a gap in the sort."""
    tmp_path = tmp_path_factory.mktemp("order")
    index: dict[str, Any] | None = None
    release = _release()
    for day, game_id in games:
        obs = (game_id % 100000 + 1, game_id % 100000 + 2)
        events, shifts = _assets(tmp_path, game_id, obs)
        fields = {"game_date": day.isoformat()}
        _write(events, _events(game_id, pbp_obs=obs[0], shift_obs=obs[1], **fields))
        _write(shifts, _shifts(game_id, pbp_obs=obs[0], shift_obs=obs[1], **fields))
        read = ((events, shifts), _events(game_id, pbp_obs=obs[0], **fields), CHECK)
        index = add_games(index, [read], release)
    assert index is not None
    keys = [(game["game_date"], game["game_id"]) for game in index["games"]]
    assert keys == sorted(keys)
    assert (index["first_game_date"], index["last_game_date"]) == (keys[0][0], keys[-1][0])


@settings(max_examples=20, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.integers(10**9, 9999999999),
            st.integers(1, 100000),
            st.integers(1, 100000),
        ),
        min_size=1,
        max_size=5,
        unique_by=lambda read: read[0],
    )
)
def test_a_second_run_of_the_same_reads_writes_the_same_entries(
    tmp_path_factory: pytest.TempPathFactory, reads: list[tuple[int, int, int]]
) -> None:
    """A retry of a finished run rebuilds the same entries, so the index does not drift."""
    tmp_path = tmp_path_factory.mktemp("replay")
    release = _release()
    first: dict[str, Any] | None = None
    second: dict[str, Any] | None = None
    for game_id, pbp, shift in reads:
        assets = _assets(tmp_path, game_id, (pbp, shift))
        events = _events(game_id, pbp_obs=pbp, shift_obs=shift)
        one: list[tuple[tuple[Path, Path], dict[str, Any], Checked]] = [(assets, events, CHECK)]
        first = add_games(first, one, release)
        second = add_games(second, one, release)
    assert first is not None and second is not None
    assert first == second


@settings(max_examples=20, deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(10**9, 9999999999), st.sampled_from(["incomplete", "no_status"])),
        max_size=4,
        unique_by=lambda item: item[0],
    )
)
def test_a_withheld_game_never_holds_an_entry(
    tmp_path_factory: pytest.TempPathFactory, withheld: list[tuple[int, str]]
) -> None:
    """The two lists of the index are disjoint, so a consumer counts each game one time."""
    tmp_path = tmp_path_factory.mktemp("withheld")
    checks = tuple(
        (game_id, ("no_status",) if reason == "no_status" else ("situation",))
        for game_id, reason in withheld
    )
    release = _release(checks)
    index = add_games(None, [(_assets(tmp_path), _events(), CHECK)], release)
    published = {game["game_id"] for game in index["games"]}
    held = {game["game_id"] for game in index["withheld"]}
    assert published & held == set()


def test_a_second_game_adds_its_entry_and_keeps_the_first(tmp_path: Path) -> None:
    """A rebuild adds an asset, so the index of the release is a read-modify-write."""
    first = add_games(None, [(_assets(tmp_path), _events(), CHECK)], RELEASE)
    other_events, other_shifts = _assets(tmp_path, OTHER_GAME)
    _write(other_events, _events(OTHER_GAME, game_date="2026-01-10"))
    _write(other_shifts, _shifts(OTHER_GAME, game_date="2026-01-10"))
    read = ((other_events, other_shifts), _events(OTHER_GAME, game_date="2026-01-10"), CHECK)
    second = add_games(first, [read], RELEASE)
    assert [game["game_id"] for game in second["games"]] == [GAME, OTHER_GAME]
    assert (second["first_game_date"], second["last_game_date"]) == ("2026-01-09", "2026-01-10")


def test_a_read_that_the_index_already_lists_keeps_one_entry(tmp_path: Path) -> None:
    """A second export of one reconciliation gives the same entry, not a copy of it."""
    assets = _assets(tmp_path)
    first = add_games(None, [(assets, _events(), CHECK)], RELEASE)
    second = add_games(first, [(assets, _events(), CHECK)], RELEASE)
    assert second["games"] == first["games"]


def test_the_withheld_list_keeps_a_game_that_the_index_does_not_hold(tmp_path: Path) -> None:
    """The refusal of one game leaves the other game of the store out of the index."""
    result = add_games(None, [(_assets(tmp_path), _events(), CHECK)], RELEASE)
    assert result["withheld"] == [{"game_id": 2025020711, "failed_checks": ["situation"]}]


def test_a_listed_game_that_the_store_turns_incomplete_leaves_the_index(tmp_path: Path) -> None:
    """The store is the authority on a status, so its newest status wins over a listed entry.

    The assets of the game stay on the release, because a published asset never changes, so the
    index moves the game from ``games`` to ``withheld`` and lists no second read of it.
    """
    assets = _assets(tmp_path)
    first = add_games(None, [(assets, _events(), CHECK)], RELEASE)
    later = _release(((GAME, ("situation",)), (2025020711, ("roster",))))
    other_events, other_shifts = _assets(tmp_path, OTHER_GAME)
    _write(other_events, _events(OTHER_GAME, game_date="2026-01-10", pbp_obs=6, shift_obs=7))
    _write(other_shifts, _shifts(OTHER_GAME, game_date="2026-01-10", pbp_obs=6, shift_obs=7))
    events = _events(OTHER_GAME, game_date="2026-01-10", pbp_obs=6, shift_obs=7)
    result = add_games(first, [((other_events, other_shifts), events, CHECK)], later)
    assert [game["game_id"] for game in result["games"]] == [OTHER_GAME]
    assert result["withheld"] == [
        {"game_id": GAME, "failed_checks": ["situation"]},
        {"game_id": 2025020711, "failed_checks": ["roster"]},
    ]


def test_a_read_of_this_run_that_the_store_withholds_stays_out_of_the_index(tmp_path: Path) -> None:
    """The store is the authority on a game that this run read as well as on a listed one.

    The season run exports for minutes, and store reconcile writes in that time. A game that
    turns ``incomplete`` after its export must not hold an entry and a withheld row at once.
    """
    other_events, other_shifts = _assets(tmp_path, OTHER_GAME)
    _write(other_events, _events(OTHER_GAME, game_date="2026-01-10"))
    _write(other_shifts, _shifts(OTHER_GAME, game_date="2026-01-10"))
    other = _events(OTHER_GAME, game_date="2026-01-10")
    store_withheld = _release(((GAME, ("situation",)),))
    reads = [(_assets(tmp_path), _events(), CHECK), ((other_events, other_shifts), other, CHECK)]
    result = add_games(None, reads, store_withheld)
    assert [game["game_id"] for game in result["games"]] == [OTHER_GAME]
    assert result["withheld"] == [{"game_id": GAME, "failed_checks": ["situation"]}]


def test_an_index_whose_every_game_is_withheld_is_refused(tmp_path: Path) -> None:
    """The index carries a date range, so it cannot hold no game at all."""
    store_withheld = _release(((GAME, ("situation",)),))
    with pytest.raises(HockeyModelError) as caught:
        add_games(None, [(_assets(tmp_path), _events(), CHECK)], store_withheld)
    assert "the store withholds every game" in str(caught.value)


def test_a_listed_game_with_no_status_row_keeps_its_entry(tmp_path: Path) -> None:
    """A rebuild invalidation leaves ``no_status`` for a short time, and it must not churn.

    The game keeps its entry and does not also appear under ``withheld``, because a consumer that
    adds up the two lists would count it twice.
    """
    assets = _assets(tmp_path)
    first = add_games(None, [(assets, _events(), CHECK)], RELEASE)
    rebuilding = _release(((GAME, ("no_status",)),))
    result = add_games(first, [(assets, _events(), CHECK)], rebuilding)
    assert [game["game_id"] for game in result["games"]] == [GAME]
    assert result["withheld"] == []


def test_a_reconcile_of_a_listed_read_updates_its_entry(tmp_path: Path) -> None:
    """The store makes the status again on one pair, so the entry of a listed read changes."""
    assets = _assets(tmp_path)
    provisional = Checked("provisional", CHECKED)
    first = add_games(None, [(assets, _events(), provisional)], RELEASE)
    settled = Checked("reconciled", "2026-01-26T01:00:00.000000+00:00")
    second = add_games(first, [(assets, _events(), settled)], RELEASE)
    assert len(second["games"]) == 1
    assert second["games"][0]["status"] == "reconciled"
    assert second["games"][0]["checked_at"] == "2026-01-26T01:00:00.000000+00:00"


def test_an_index_that_would_pass_the_asset_cap_of_the_release_is_refused(tmp_path: Path) -> None:
    """GitHub holds 1,000 assets in one release, so the index stops at 499 reads of one season."""
    listed = [
        {
            "game_id": 2025000000 + index,
            "pbp_obs": 1,
            "shift_obs": 2,
            "game_date": "2026-01-09",
            "status": "reconciled",
            "checked_at": "2026-01-25T01:00:00.000000+00:00",
            "file": f"pbp-20252026-{2025000000 + index}-1-2.json",
            "sha256": "a" * 64,
            "shifts_file": f"pbp-20252026-{2025000000 + index}-1-2-shifts.json",
            "shifts_sha256": "b" * 64,
        }
        for index in range((MAX_RELEASE_ASSETS - 1) // ASSETS_PER_READ)
    ]
    full = {
        "schema_version": SCHEMA_VERSION,
        "season": SEASON,
        "generated_at": GENERATED_AT,
        "first_game_date": "2026-01-09",
        "last_game_date": "2026-01-09",
        "games": listed,
        "withheld": [],
    }
    held = MAX_RELEASE_ASSETS - 1
    release = _release(asset_count=held)
    with pytest.raises(HockeyModelError, match="holds 999 assets, and this run adds 2"):
        add_games(full, [(_assets(tmp_path), _events(), CHECK)], release)


def test_the_asset_cap_counts_the_assets_of_the_release_and_not_its_entries(tmp_path: Path) -> None:
    """An orphan asset of a partial run uses a slot, so the count comes from the release."""
    release = _release(asset_count=MAX_RELEASE_ASSETS - 1)
    with pytest.raises(HockeyModelError, match="holds 999 assets, and this run adds 2"):
        add_games(None, [(_assets(tmp_path), _events(), CHECK)], release)


def test_a_run_that_only_replaces_a_listed_entry_passes_at_the_cap(tmp_path: Path) -> None:
    """The count of the release holds its index, so a replaced index takes no second slot."""
    assets = _assets(tmp_path)
    first = add_games(None, [(assets, _events(), CHECK)], RELEASE)
    settled = Checked("provisional", "2026-01-26T01:00:00.000000+00:00")
    full = _release(asset_count=MAX_RELEASE_ASSETS, uploads=0)
    result = add_games(first, [(assets, _events(), settled)], full)
    assert result["games"][0]["status"] == "provisional"


def test_an_index_of_another_season_is_refused(tmp_path: Path) -> None:
    first = deepcopy(add_games(None, [(_assets(tmp_path), _events(), CHECK)], RELEASE))
    first["season"] = 20242025
    with pytest.raises(HockeyModelError, match="the index is for season 20242025, not 20252026"):
        add_games(first, [(_assets(tmp_path), _events(), CHECK)], RELEASE)


def test_write_index_refuses_an_asset_of_another_season(tmp_path: Path) -> None:
    """The release is one season, so the asset must belong to it."""
    events, shifts = _assets(tmp_path)
    _write(events, _events(season=20242025))
    with pytest.raises(HockeyModelError, match="is for season 20242025, not 20252026"):
        write_index(
            [((events, shifts), CHECK)], RELEASE, None, tmp_path / "index-pbp-20252026.json"
        )
    assert not (tmp_path / "index-pbp-20252026.json").exists()


@settings(max_examples=25, deadline=None)
@given(
    st.dates(date(2025, 9, 1), date(2026, 6, 30)),
    st.integers(10**9, 9999999999),
    st.integers(1, 100000),
    st.integers(1, 100000),
    st.sampled_from(["reconciled", "provisional"]),
)
def test_the_index_that_lands_on_disk_is_the_index_that_was_built(
    tmp_path_factory: pytest.TempPathFactory,
    day: date,
    game_id: int,
    pbp: int,
    shift: int,
    status: str,
) -> None:
    """A write of the index loses nothing, so the file that a consumer reads is the one built."""
    tmp_path = tmp_path_factory.mktemp("index")
    obs = (pbp, shift)
    checked = Checked(status, CHECKED)
    events, shifts = _assets(tmp_path, game_id, obs)
    fields = {"game_date": day.isoformat()}
    _write(events, _events(game_id, pbp_obs=pbp, shift_obs=shift, **fields))
    _write(shifts, _shifts(game_id, pbp_obs=pbp, shift_obs=shift, **fields))
    release = _release()
    out = tmp_path / "index-pbp-20252026.json"
    write_index([((events, shifts), checked)], release, None, out)
    events_payload = read_json_object(events, "pbp-index", "events asset")
    assert read_json_object(out, "pbp-index", "index") == add_games(
        None, [((events, shifts), events_payload, checked)], release
    )


def test_write_index_returns_the_count_of_listed_games(tmp_path: Path) -> None:
    out = tmp_path / "index-pbp-20252026.json"
    events, shifts = _assets(tmp_path)
    assert write_index([((events, shifts), CHECK)], RELEASE, None, out) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["games"][0]["file"] == events.name


def test_write_index_adds_to_an_existing_index(tmp_path: Path) -> None:
    out = tmp_path / "index-pbp-20252026.json"
    first_events, first_shifts = _assets(tmp_path)
    write_index([((first_events, first_shifts), CHECK)], RELEASE, None, out)
    second_events, second_shifts = _assets(tmp_path, OTHER_GAME)
    _write(second_events, _events(OTHER_GAME, game_date="2026-01-10"))
    _write(second_shifts, _shifts(OTHER_GAME, game_date="2026-01-10"))
    assert write_index([((second_events, second_shifts), CHECK)], RELEASE, out, out) == 2


def test_write_index_refuses_an_index_that_is_not_json(tmp_path: Path) -> None:
    out = tmp_path / "index-pbp-20252026.json"
    out.write_text("not json", encoding="utf-8")
    events, shifts = _assets(tmp_path)
    with pytest.raises(HockeyModelError, match="cannot read the index"):
        write_index([((events, shifts), CHECK)], RELEASE, out, out)


def _store(tmp_path: Path) -> str:
    """Write a store that holds one withheld game and one reconciled game of the season.

    The command opens the store a second time, so this one is closed before the command runs.
    The reconciled game is the one that the assets describe, and its check is what the index
    carries at the game.
    """
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        seed_game(connection, 2025020711, "2026-01-11T01:00:00+00:00")
        seed_game(connection, GAME, "2026-01-10T01:00:00+00:00")
        connection.execute(
            "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
            " VALUES (4, 'nhl_pbp', 'u', ?, ?, 'ok', 'p'),"
            " (5, 'nhl_shifts', 'u', ?, ?, 'ok', 'p')",
            (str(GAME), CHECKED, str(GAME), CHECKED),
        )
        connection.execute(
            "INSERT INTO event_status VALUES (?, 4, 5, 'reconciled', ?, '[]')", (GAME, CHECKED)
        )
        connection.commit()
    finally:
        connection.close()
    return str(path)


def _export(out: Path, store: str, game: int = GAME) -> list[str]:
    return ["pbp-export", "--game", str(game), "--out-dir", str(out), "--db", store]


def test_the_export_command_refuses_a_game_that_the_store_does_not_hold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A store with no publishable game writes no file, and the message names the game."""
    out = tmp_path / "assets"
    missing = 2025020799
    assert cli.main(_export(out, _store(tmp_path), game=missing)) != 0
    assert f"the store holds no game {missing}" in capsys.readouterr().err
    assert not out.exists()


def _publishable_store(tmp_path: Path) -> str:
    """Write a store that holds one reconciled game, and return its path."""
    path = tmp_path / "store.db"
    connection = connect(path)
    try:
        seed_game(connection, GAME, "2026-01-10T01:00:00+00:00", home="EDM", away="LAK")
        connection.execute(
            "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
            " VALUES (1, 'nhl_pbp', 'u', '2025020709', ?, 'ok', 'p'),"
            " (2, 'nhl_shifts', 'u', '2025020709', ?, 'ok', 'p')",
            (CHECKED, CHECKED),
        )
        connection.execute(
            "INSERT INTO event_status VALUES (?, 1, 2, 'reconciled', ?, '[]')", (GAME, CHECKED)
        )
        connection.commit()
    finally:
        connection.close()
    return str(path)


def test_the_export_command_writes_both_assets_of_a_publishable_game(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command writes the two files under their published names, and prints their counts."""
    out = tmp_path / "assets"
    assert cli.main(_export(out, _publishable_store(tmp_path))) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == {
        "game_id": GAME,
        "season": SEASON,
        "game_date": "2026-01-09",
        "files": [
            str(out / asset_name(SEASON, GAME, (1, 2), shifts=False)),
            str(out / asset_name(SEASON, GAME, (1, 2), shifts=True)),
        ],
        "events": 0,
        "roster": 0,
        "shifts": 0,
    }
    asset = GameAsset(GAME, SEASON, "2026-01-09", (1, 2), {}, {})
    check_index(add_games(None, [(asset_paths(asset, out), _events(), CHECK)], RELEASE))


def _index_args(store: str, assets: tuple[Path, Path], out: Path) -> list[str]:
    return [
        "pbp-index",
        "--db",
        store,
        "--season",
        str(SEASON),
        "--events",
        str(assets[0]),
        "--shifts",
        str(assets[1]),
        "--out",
        str(out),
    ]


def test_the_index_command_refuses_an_asset_that_a_person_edited(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The index reads both files again, so an edit after the export stops the run."""
    assets = _assets(tmp_path)
    _write(assets[0], {**_events(), "status": "incomplete"})
    out = tmp_path / "index-pbp-20252026.json"
    assert cli.main(_index_args(_store(tmp_path), assets, out)) != 0
    assert "pbp_events.schema.json" in capsys.readouterr().err
    assert not out.exists()


def test_the_index_command_refuses_a_season_flag_that_names_another_season(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A game of another season in one index would put two seasons in one release."""
    assets = _assets(tmp_path)
    out = tmp_path / "index-pbp-20252026.json"
    args = _index_args(_store(tmp_path), assets, out)
    args[args.index(str(SEASON))] = "20242025"
    assert cli.main(args) != 0
    assert f"a game of season {SEASON}, not 20242025" in capsys.readouterr().err
    assert not out.exists()


def test_the_index_command_refuses_an_asset_with_no_season(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The season check reads a checked payload, so a missing key names the schema, not a key."""
    assets = _assets(tmp_path)
    _write(assets[0], {key: value for key, value in _events().items() if key != "season"})
    out = tmp_path / "index-pbp-20252026.json"
    assert cli.main(_index_args(_store(tmp_path), assets, out)) != 0
    assert "'season' is a required property" in capsys.readouterr().err
    assert not out.exists()


def test_the_index_command_writes_the_index_of_the_season(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assets = _assets(tmp_path)
    out = tmp_path / "index-pbp-20252026.json"
    assert cli.main(_index_args(_store(tmp_path), assets, out)) == 0
    printed = json.loads(capsys.readouterr().out)
    assert (printed["games"], printed["file"], printed["withheld"]) == (
        1,
        out.name,
        1,
    )
    index = json.loads(out.read_text(encoding="utf-8"))
    check_index(index)
    assert index["withheld"] == [{"game_id": 2025020711, "failed_checks": ["no_status"]}]
    assert [(game["status"], game["checked_at"]) for game in index["games"]] == [
        ("reconciled", CHECKED)
    ]


def test_the_index_command_refuses_a_read_that_the_store_moved_past(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The status belongs to one observation pair, so a newer read leaves no row for this one."""
    store = _store(tmp_path)
    connection = connect(Path(store))
    try:
        connection.execute(
            "INSERT INTO observations (obs_id, source, url, key, fetched_at, status, parser)"
            " VALUES (6, 'nhl_shifts', 'u', ?, ?, 'ok', 'p')",
            (str(GAME), CHECKED),
        )
        connection.execute("UPDATE event_status SET shift_obs = 6")
        connection.commit()
    finally:
        connection.close()
    assets = _assets(tmp_path)
    out = tmp_path / "index-pbp-20252026.json"
    assert cli.main(_index_args(store, assets, out)) != 0
    err = capsys.readouterr().err
    assert f"game {GAME}, read 4-5" in err
    assert "The store moved past this read; export again." in err
    assert not out.exists()


def test_the_index_command_refuses_a_read_whose_status_it_does_not_publish(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reconcile to ``incomplete`` on the same pair must refuse here, not fail inside the index.

    The export refuses an incomplete game, so the store turns the pair to ``incomplete`` between the
    export and the index. The index then has no entry to write, and the run must say so before any
    upload.
    """
    store = _store(tmp_path)
    connection = connect(Path(store))
    try:
        connection.execute("UPDATE event_status SET status = 'incomplete'")
        connection.commit()
    finally:
        connection.close()
    assets = _assets(tmp_path)
    out = tmp_path / "index-pbp-20252026.json"
    assert cli.main(_index_args(store, assets, out)) != 0
    err = capsys.readouterr().err
    assert f"game {GAME}, read 4-5, is incomplete" in err
    assert "The store moved past this read; export again." in err
    assert not out.exists()


def test_the_index_command_counts_three_uploads_from_the_release_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A hand run reads the release list, and a release with no index takes it as a third asset."""
    assets = _assets(tmp_path)
    out = tmp_path / "index-pbp-20252026.json"
    listing = tmp_path / "release.txt"
    held = MAX_RELEASE_ASSETS - 2
    names = "".join(f"filler-{number}.zip\n" for number in range(held))
    listing.write_text(names, encoding="utf-8")
    args = _index_args(_store(tmp_path), assets, out)
    args += ["--release-list", str(listing)]
    assert cli.main(args) != 0
    err = capsys.readouterr().err
    assert f"holds {held} assets, and this run adds 3" in err
    assert not out.exists()
