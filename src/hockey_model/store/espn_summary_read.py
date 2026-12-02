"""The newest ESPN summary read of a stored game, and the notes of a check that reads it (#35).

A read that failed, or that the store refused, is the newest read of the game. A check reports
that read instead of an older summary, because an older summary hides the failure.
Design: docs/design/pbp-shift-dataset.md
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from hockey_model.store.archive import OK, SHAPE_ERROR
from hockey_model.store.source_reads import ESPN_SUMMARY
from hockey_model.store.stored_time import read_stored_time

NO_SUMMARY = (
    "no ESPN summary is stored for the game, because no ESPN event matched it "
    "or the summary is not read yet"
)
NO_ROWS = "the newest ESPN summary has no rows"
REFUSED = "the newest ESPN summary was refused ({error})"
FAILED_READ = "the newest ESPN summary read did not give rows: status {status} ({error})"
NO_REASON = "no reason recorded"
_ROW_FIX = "repair the row in observations"


@dataclass(frozen=True, slots=True)
class SummaryRead:
    """The newest ESPN summary read of a game, its status, and whether it holds a skater row.

    ``error`` holds the cause that the read recorded. A failed fetch names its own reason, and a
    refusal names the fault that the parser found. ``fetched_at`` is when the read ran, which the
    settled rule compares with the last revisit day.
    """

    obs_id: int
    status: str
    has_rows: bool
    fetched_at: datetime
    error: str | None = None

    @property
    def usable(self) -> bool:
        """Return True when the read holds rows that a check can compare."""
        return self.has_rows and self.status in (OK, SHAPE_ERROR)


def newest_summary(conn: sqlite3.Connection, game_id: int) -> SummaryRead | None:
    """Return the newest ESPN read of the game whatever its status, or None for no read."""
    found = conn.execute(
        "SELECT o.obs_id, o.status, EXISTS"
        " (SELECT 1 FROM espn_skater_toi r WHERE r.obs_id = o.obs_id), o.fetched_at, o.error"
        " FROM observations o WHERE o.source = ? AND o.key = ?"
        " ORDER BY o.fetched_at DESC, o.obs_id DESC LIMIT 1",
        (ESPN_SUMMARY, str(game_id)),
    ).fetchone()
    if found is None:
        return None
    return SummaryRead(
        found[0],
        found[1],
        bool(found[2]),
        read_stored_time(found[3], f"read the newest ESPN summary of game {game_id}", _ROW_FIX),
        found[4],
    )


def reason_for_no_rows(read: SummaryRead) -> str:
    """Return the reason that a check gives when the newest read holds no row it can compare.

    A refusal names the fault that the parser found, and a failed fetch names its status and its
    cause. The two read differently, because the operator fixes a different thing for each.
    """
    error = read.error or NO_REASON
    if read.status == SHAPE_ERROR:
        return REFUSED.format(error=error)
    if read.status != OK:
        return FAILED_READ.format(status=read.status, error=error)
    return NO_ROWS
