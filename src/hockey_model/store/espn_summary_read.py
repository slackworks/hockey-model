"""The newest ESPN summary read of a stored game, and the notes of a check that reads it (#35).

A read that failed, or that the store refused, is the newest read of the game. A check reports
that read instead of an older summary, because an older summary hides the failure.
Design: docs/design/pbp-shift-dataset.md
"""

import sqlite3
from dataclasses import dataclass

from hockey_model.store.archive import OK, SHAPE_ERROR
from hockey_model.store.source_reads import ESPN_SUMMARY

NO_SUMMARY = (
    "no ESPN summary is stored for the game, because no ESPN event matched it "
    "or the summary is not read yet"
)
NO_ROWS = "the newest ESPN summary has no rows"
FAILED_READ = "the newest ESPN summary read did not give rows: status {status}"


@dataclass(frozen=True, slots=True)
class SummaryRead:
    """The newest ESPN summary read of a game, its status, and whether it holds a skater row."""

    obs_id: int
    status: str
    has_rows: bool

    @property
    def usable(self) -> bool:
        """Return True when the read holds rows that a check can compare."""
        return self.has_rows and self.status in (OK, SHAPE_ERROR)


def newest_summary(conn: sqlite3.Connection, game_id: int) -> SummaryRead | None:
    """Return the newest ESPN read of the game whatever its status, or None for no read."""
    found = conn.execute(
        "SELECT o.obs_id, o.status, EXISTS"
        " (SELECT 1 FROM espn_skater_toi r WHERE r.obs_id = o.obs_id)"
        " FROM observations o WHERE o.source = ? AND o.key = ?"
        " ORDER BY o.fetched_at DESC, o.obs_id DESC LIMIT 1",
        (ESPN_SUMMARY, str(game_id)),
    ).fetchone()
    return None if found is None else SummaryRead(found[0], found[1], bool(found[2]))


def reason_for_no_rows(read: SummaryRead) -> str:
    """Return the reason that a check gives when the newest read holds no row it can compare.

    A read that failed reports its status, because the status explains the failure.
    """
    if read.status not in (OK, SHAPE_ERROR):
        return FAILED_READ.format(status=read.status)
    return NO_ROWS
