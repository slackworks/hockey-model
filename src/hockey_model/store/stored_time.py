"""Parse a time that the store wrote, and name the row when it does not parse (#35)."""

from datetime import datetime

from hockey_model.store.db import StoreError
from hockey_model.store.timestamps import parse_iso_utc
from hockey_model.types import HockeyModelError


def read_stored_time(text: object, operation: str, fix: str) -> datetime:
    """Parse a stored time, or raise a store error that names the operation and the fix.

    A stored time that is not text, or that is not an ISO 8601 time in UTC, is a corrupt row.
    The caller names the operation that read the row, and the table that a person repairs.
    """
    try:
        return parse_iso_utc(text)
    except HockeyModelError as exc:
        raise StoreError(
            f"{operation}: the stored time {text!r} does not parse ({exc}); {fix}"
        ) from exc
