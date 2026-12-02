"""Properties of the hashes and of the snapshot rows behind a frozen forecast (#36)."""

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from seeding import add_game, add_goalie, add_team_form, artifact, fresh_store, utc

from hockey_model.forecast.files import content_sha256
from hockey_model.forecast.predict import predict_games
from hockey_model.forecast.snapshot import load_snapshot, take_snapshot
from hockey_model.game_model.logistic import LogisticFit
from hockey_model.store.archive import canonical_bytes
from hockey_model.store.fit_identity import artifact_id_of
from hockey_model.store.provenance import training_inputs
from hockey_model.store.reads import LATEST_GAME
from hockey_model.store.source_reads import record_read
from hockey_model.store.timestamps import iso_utc

_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53), max_value=2**53),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(),
)
_JSON = st.recursive(
    _SCALARS,
    lambda inner: st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.text(), inner, max_size=3)
    ),
    max_leaves=10,
)
_DOCUMENTS = st.dictionaries(st.text(), _JSON, max_size=5)
_START = utc("2026-01-01T00:00")


@contextmanager
def _store() -> Generator[sqlite3.Connection]:
    """A new store for one example."""
    with TemporaryDirectory() as directory, fresh_store(Path(directory)) as conn:
        yield conn


@given(_DOCUMENTS)
def test_the_byte_form_and_the_hash_do_not_depend_on_key_order(document: dict[str, Any]) -> None:
    turned = dict(reversed(list(document.items())))

    assert canonical_bytes(turned) == canonical_bytes(document)
    assert json.loads(canonical_bytes(document)) == document
    assert content_sha256(turned) == content_sha256(document)


@given(_DOCUMENTS, st.text())
def test_the_content_hash_leaves_its_own_field_out(document: dict[str, Any], digest: str) -> None:
    without = {key: value for key, value in document.items() if key != "content_sha256"}

    assert content_sha256({**without, "content_sha256": digest}) == content_sha256(without)


@given(
    features=st.lists(st.text(), min_size=1, max_size=3),
    through=st.one_of(st.none(), st.integers()),
    weights=st.dictionaries(
        st.text().filter(lambda key: key != "artifact_id"), _JSON, min_size=1, max_size=4
    ),
)
def test_the_artifact_id_survives_json_and_follows_every_change(
    features: list[str], through: int | None, weights: dict[str, Any]
) -> None:
    first = artifact_id_of(features, through, weights)
    reread = json.loads(json.dumps(weights))

    assert artifact_id_of(features, through, {**reread, "artifact_id": first}) == first
    assert artifact_id_of([*features, "more"], through, weights) != first
    assert artifact_id_of(features, 0 if through is None else through + 1, weights) != first
    key = next(iter(weights))
    assert artifact_id_of(features, through, {**weights, key: [weights[key]]}) != first


@given(
    rows=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=99),
            st.text(),
            st.one_of(st.none(), st.floats(allow_nan=False, allow_infinity=False)),
            st.one_of(st.none(), st.integers(min_value=0, max_value=20)),
        ),
        max_size=6,
        unique_by=lambda row: row[0],
    )
)
@settings(max_examples=30)
def test_every_column_type_survives_the_snapshot_file(
    rows: list[tuple[int, str, float | None, int | None]],
) -> None:
    with _store() as conn:
        for nhl_id, team, expected, goals in rows:
            conn.execute(
                "INSERT INTO mp_goalie_games VALUES (1,?,?,?,?,?)",
                (nhl_id, team, expected, goals, iso_utc(_START)),
            )
        tables = take_snapshot(conn, [], [], LATEST_GAME)
        loaded = load_snapshot(json.loads(canonical_bytes(tables)))
        query = "SELECT * FROM mp_goalie_games ORDER BY rowid"
        try:
            assert loaded.execute(query).fetchall() == conn.execute(query).fetchall()
        finally:
            loaded.close()


# One later read of a stored game: the game, the hours after the first read, the score, and
# whether the read is final.
_REVISIONS = st.lists(
    st.tuples(
        st.integers(min_value=1, max_value=5),
        st.integers(min_value=1, max_value=200),
        st.tuples(st.integers(0, 6), st.integers(7, 9)),
        st.booleans(),
    ),
    max_size=8,
    unique_by=lambda read: (read[0], read[1]),
)


def _history(
    conn: sqlite3.Connection, revisions: list[tuple[int, int, tuple[int, int], bool]]
) -> None:
    first = _START + timedelta(days=30)
    for game_id in range(1, 6):
        start = f"2026-01-0{game_id * 2 - 1}T00:00"
        add_game(conn, game_id, start, fetched_at=first)
        add_goalie(conn, game_id, "TOR", 101, "Joseph Woll", fetched_at=first)
        add_team_form(conn, game_id, "TOR", 3.0, 2.0, fetched_at=first)
        add_team_form(conn, game_id, "BOS", 2.0, 3.0, fetched_at=first)
    add_game(conn, 9, "2026-01-20T23:00", state="FUT", fetched_at=first)
    for game_id, hours, score, final in revisions:
        later = first + timedelta(hours=hours)
        start = f"2026-01-0{game_id * 2 - 1}T00:00"
        state = "OFF" if final else "LIVE"
        add_game(conn, game_id, start, state=state, score=score, fetched_at=later)
        add_team_form(conn, game_id, "TOR", float(score[0]), float(score[1]), fetched_at=later)
        ok = None if final else "boom"
        record_read(conn, "nhl_scores", f"u{game_id % 3}", _START + timedelta(hours=hours), ok)


@given(revisions=_REVISIONS, hour=st.integers(min_value=0, max_value=23))
@settings(max_examples=25)
def test_a_snapshot_predicts_what_the_whole_store_predicts(
    revisions: list[tuple[int, int, tuple[int, int], bool]], hour: int
) -> None:
    fit = artifact(
        LogisticFit(
            ("xg_form", "goalie_gsax", "rest"),
            0.1,
            0.9,
            {"xg_form": 0.5, "goalie_gsax": 0.2, "rest": 0.05},
        )
    )
    cutoff = utc(f"2026-01-20T{hour:02d}:00")
    with _store() as conn:
        _history(conn, revisions)
        games = [(9, iso_utc(cutoff))]
        loaded = load_snapshot(take_snapshot(conn, [9], [cutoff], LATEST_GAME))
        try:
            assert predict_games(loaded, fit, games, 0.8) == predict_games(conn, fit, games, 0.8)
        finally:
            loaded.close()


@given(
    reads=st.lists(
        st.tuples(st.sampled_from("ab"), st.integers(min_value=0, max_value=9), st.booleans()),
        max_size=12,
    ),
    cutoff=st.integers(min_value=0, max_value=10),
)
@settings(max_examples=60)
def test_the_source_rows_are_the_last_good_read_and_the_failures_after_it(
    reads: list[tuple[str, int, bool]], cutoff: int
) -> None:
    with _store() as conn:
        for url, hour, ok in reads:
            record_read(conn, "s", url, _START + timedelta(hours=hour), None if ok else "boom")
        at = _START + timedelta(hours=cutoff)
        kept = take_snapshot(conn, [], [at], LATEST_GAME)["source_reads"]["rows"]
    expected: list[tuple[str, str, int]] = []
    for url in "ab":
        # The row order breaks a tie on the time, so sort by time and keep that order.
        found = sorted(
            ((hour, row, ok) for row, (name, hour, ok) in enumerate(reads) if name == url),
        )
        before = [entry for entry in found if entry[0] < cutoff]
        good = [index for index, entry in enumerate(before) if entry[2]]
        start = good[-1] if good else 0
        expected.extend(
            (url, iso_utc(_START + timedelta(hours=h)), int(ok)) for h, _, ok in before[start:]
        )

    assert sorted((row[1], row[2], row[3]) for row in kept) == sorted(expected)


@given(
    day=st.integers(min_value=1, max_value=28),
    bound=st.integers(min_value=2, max_value=27),
)
@settings(max_examples=25)
def test_only_a_game_up_to_the_cutoff_is_a_training_input(day: int, bound: int) -> None:
    through, cut = 20252026, utc(f"2026-01-{bound:02d}T00:00")
    start = f"2026-01-{day:02d}T00:00"
    with _store() as conn:
        add_game(conn, 1, "2026-01-01T00:00")
        before = training_inputs(conn, through, cut)["inputs_sha256"]
        add_game(conn, 2, start, fetched_at=utc("2027-01-01T00:00"))
        after = training_inputs(conn, through, cut)["inputs_sha256"]

    assert (after == before) == (day > bound)
