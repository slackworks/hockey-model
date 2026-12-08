"""Shared helpers for the tests of research code (H5 of docs/design/research-harness.md)."""

import sqlite3
from collections.abc import Callable


def assert_future_invariant(
    build: Callable[[sqlite3.Connection], object],
    store: sqlite3.Connection,
    add_future_rows: Callable[[sqlite3.Connection], None],
) -> None:
    """Assert that rows which start after the cutoff do not change what ``build`` returns."""
    before = build(store)
    add_future_rows(store)
    assert build(store) == before
