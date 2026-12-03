"""Where a fit came from: its basis, its training inputs, its sources, and its code (#36).

A hash names the data that a fit read. It does not show that the data holds no later knowledge:
the MoneyPuck expected-goals model of today still scored the past games.
Design: docs/design/artifact-provenance.md
"""

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from importlib.metadata import version
from typing import Any

from hockey_model.game_model.basis import feature_basis, hyperparameters
from hockey_model.game_model.seasons import ELO_BURN_IN, FIT_FIRST
from hockey_model.game_model.training import last_trained_start
from hockey_model.json_hash import json_sha256
from hockey_model.store.reads import LATEST_GAME
from hockey_model.store.timestamps import iso_utc, parse_iso_utc
from hockey_model.types import HockeyModelError

# The final games that a fit read. The Elo replays from the burn-in season.
_TRAINED = (
    "WITH trained AS (SELECT * FROM latest_final_games"
    " WHERE season BETWEEN :burn_in AND :through AND start_utc <= :cutoff) "
)
# The columns that a feature or the Elo can read. The fetch time is left out, so a second read
# with the same values keeps the hash. The state is left out, because FINAL becomes OFF with no
# change of the result.
_INPUT_QUERIES = {
    "games": "SELECT game_id, season, game_type, start_utc, home, away, home_score, away_score,"
    " last_period FROM trained ORDER BY game_id",
    "goalie_games": "SELECT w.game_id, w.team, w.nhl_id, w.toi_seconds, w.started"
    " FROM goalie_games w JOIN trained t ON t.game_id = w.game_id"
    " ORDER BY w.game_id, w.nhl_id",
    "mp_team_games": "SELECT m.game_id, m.team, m.xg_for, m.xg_against"
    " FROM latest_mp_team_games m JOIN trained t ON t.game_id = m.game_id"
    " ORDER BY m.game_id, m.team",
    "mp_goalie_games": "SELECT m.game_id, m.nhl_id, m.xg_against, m.goals_against"
    " FROM latest_mp_goalie_games m JOIN trained t ON t.game_id = m.game_id"
    " ORDER BY m.game_id, m.nhl_id",
}


def training_inputs(
    conn: sqlite3.Connection, through: int, trained_through: datetime | None
) -> dict[str, Any]:
    """Return the games and the input hashes of a fit through ``through``.

    ``trained_through`` is the start of the newest game that the fit read. A game that starts
    later is not an input, so a new result does not change the hashes of a saved fit.
    """
    values = {
        "burn_in": ELO_BURN_IN,
        "through": through,
        "cutoff": iso_utc(trained_through or LATEST_GAME),
    }
    rows = {
        table: conn.execute(_TRAINED + query, values).fetchall()
        for table, query in _INPUT_QUERIES.items()
    }
    hashes = {table: json_sha256(found) for table, found in rows.items()}
    return {
        "first_season": FIT_FIRST,
        "through_season": through,
        "trained_through": None if trained_through is None else iso_utc(trained_through),
        "game_count": len(rows["games"]),
        "game_ids_sha256": json_sha256([row[0] for row in rows["games"]]),
        "inputs": hashes,
        "inputs_sha256": json_sha256(hashes),
    }


def source_digests(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Return, for each source, its fetch count and a hash of the archived payload hashes.

    This names the store at fit time. It is not a list of the inputs of the fit: it holds
    fetches after the training cutoff too. ``training_inputs`` names the inputs.
    """
    counts = conn.execute(
        "SELECT source, COUNT(*), COUNT(*) - COUNT(sha256) FROM observations"
        " GROUP BY source ORDER BY source"
    ).fetchall()
    digests: dict[str, dict[str, Any]] = {}
    for source, total, without in counts:
        found = conn.execute(
            "SELECT sha256 FROM observations WHERE source = ? AND sha256 IS NOT NULL"
            " ORDER BY sha256",
            (source,),
        )
        digests[source] = {
            "observations": total,
            "without_payload": without,
            "payloads_sha256": json_sha256([sha for (sha,) in found]),
        }
    return digests


def fit_provenance(
    conn: sqlite3.Connection,
    features: Sequence[str],
    through: int,
    trained_through: datetime | None,
    *,
    code_revision: str | None,
) -> dict[str, Any]:
    """Return the provenance record of a fit. ``code_revision`` None means that it is unknown."""
    training = training_inputs(conn, through, trained_through)
    return {
        "basis": feature_basis(features),
        "hyperparameters": hyperparameters(),
        "training": training,
        "sources": source_digests(conn),
        "code_revision": code_revision,
        "package_version": version("hockey-model"),
        # The artifact that a fit comes from is the set of its training inputs.
        "parents": [training["inputs_sha256"]],
    }


def check_inputs_unchanged(conn: sqlite3.Connection, provenance: dict[str, Any]) -> None:
    """Raise when a write changed or added a training input after ``provenance`` was taken.

    A fit reads the store for minutes, so the record could name rows that the fit did not read.
    """
    saved = provenance["training"]
    cutoff = saved["trained_through"]
    bound = None if cutoff is None else parse_iso_utc(cutoff)
    now = training_inputs(conn, saved["through_season"], bound)
    # A result that arrived after the cutoff was taken can be in the rows that the fit read.
    newest = last_trained_start(conn, saved["through_season"])
    if now["inputs_sha256"] != saved["inputs_sha256"] or newest != bound:
        raise HockeyModelError(
            "fit: a training input changed while the fit ran, so nothing was saved; "
            "stop the other writer, then run `hockey-model fit` again"
        )
