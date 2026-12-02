"""Tests for the read of a time that the store wrote (#35)."""

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hockey_model.store.db import StoreError
from hockey_model.store.stored_time import read_stored_time
from hockey_model.store.timestamps import iso_utc

OPERATION = "read game 1 boxscore revision 1"
FIX = "fix the row, or read the boxscore again"


@given(moment=st.datetimes(timezones=st.timezones() | st.just(UTC)))
def test_a_stored_time_reads_back_as_utc(moment: datetime) -> None:
    assert read_stored_time(iso_utc(moment), OPERATION, FIX) == moment.astimezone(UTC)


@given(text=st.text())
def test_any_text_reads_or_names_the_operation_and_the_fix(text: str) -> None:
    """A text that does not parse is a store error of one shape, whatever the text is."""
    try:
        read_stored_time(text, OPERATION, FIX)
    except StoreError as exc:
        assert OPERATION in str(exc)
        assert FIX in str(exc)
        assert repr(text) in str(exc)


@given(value=st.one_of(st.none(), st.integers(), st.binary(), st.floats()))
def test_a_value_that_is_not_text_is_a_store_error(value: object) -> None:
    with pytest.raises(StoreError, match="not text"):
        read_stored_time(value, OPERATION, FIX)
