"""A small seeded store with every input that a fit and a prediction read (#36)."""

import sqlite3
from datetime import UTC, datetime

from seeding import FETCHED, add_game, add_goalie, add_goalie_form, add_team_form

from hockey_model.game_model.logistic import LogisticFit
from hockey_model.store.fits import FitRecord, save_fit
from hockey_model.store.provenance import fit_provenance

THROUGH = 20252026
TRAINED_THROUGH = datetime(2026, 1, 12, 0, 0, tzinfo=UTC)
CREATED = datetime(2026, 1, 13, tzinfo=UTC)
FIT = LogisticFit(("xg_form", "rest"), 0.1, 0.9, {"xg_form": 0.5, "rest": 0.05})


def seed_inputs(conn: sqlite3.Connection, read_at: datetime = FETCHED) -> None:
    """Store three final games and one game to come, with goalie lines and MoneyPuck rows."""
    add_game(conn, 1, "2026-01-08T00:00", "TOR", "BOS", fetched_at=read_at)
    add_game(conn, 2, "2026-01-10T00:00", "BOS", "TOR", fetched_at=read_at)
    add_game(conn, 3, "2026-01-12T00:00", "TOR", "BOS", fetched_at=read_at)
    add_game(conn, 9, "2026-01-20T23:00", "TOR", "BOS", state="FUT", fetched_at=read_at)
    for game_id in (1, 2, 3):
        add_goalie(conn, game_id, "TOR", 101, "Joseph Woll", fetched_at=read_at)
        add_goalie(conn, game_id, "BOS", 201, "Jeremy Swayman", fetched_at=read_at)
        add_team_form(conn, game_id, "TOR", 3.0, 2.0, fetched_at=read_at)
        add_team_form(conn, game_id, "BOS", 2.0, 3.0, fetched_at=read_at)
        add_goalie_form(conn, game_id, 101, 2.5, 2, fetched_at=read_at)


def save_provenanced(
    conn: sqlite3.Connection,
    fit: LogisticFit = FIT,
    *,
    label: str | None = "live",
    code_revision: str | None = "abc123",
) -> int:
    """Save ``fit`` with the provenance of the seeded inputs, and return its id."""
    provenance = fit_provenance(
        conn, fit.features, THROUGH, TRAINED_THROUGH, code_revision=code_revision
    )
    record = FitRecord(
        fit,
        THROUGH,
        CREATED,
        label=label,
        trained_through=TRAINED_THROUGH,
        provenance=provenance,
    )
    return save_fit(conn, record)
