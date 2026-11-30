"""Tests for scripts/pbp-games.sh, which reads the game ids of one publish run (#391)."""

import os

import pytest
from hypothesis import given
from hypothesis import strategies as st
from report_script_support import _run

TEN_DIGITS = st.integers(min_value=2_000_000_000, max_value=2_999_999_999).map(str)
# Every separator that the usage text names, and the CRLF pair of a Windows paste.
SEPARATORS = [" ", ",", ", ", "  ", "\n", "\r\n", " \n ", ",\n"]


def _games(text: str) -> tuple[int, list[str], str]:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--input", text)
    return result.returncode, result.stdout.splitlines(), result.stderr


def test_one_game_prints_that_game() -> None:
    assert _games("2025020709") == (0, ["2025020709"], "")


@pytest.mark.parametrize("separator", SEPARATORS)
def test_a_list_keeps_the_order_that_the_input_names(separator: str) -> None:
    """A space, a comma, a line break, and a CRLF all separate two ids."""
    code, lines, _ = _games(f"2025020710{separator}2025020709")
    assert code == 0
    assert lines == ["2025020710", "2025020709"]


@given(
    ids=st.lists(TEN_DIGITS, min_size=1, max_size=6, unique=True),
    sep=st.sampled_from(SEPARATORS),
)
def test_every_separator_reads_the_whole_list(ids: list[str], sep: str) -> None:
    """No separator may drop an id: a dropped id is a game that the run never publishes."""
    code, lines, err = _games(sep.join(ids))
    assert (code, lines, err) == (0, ids, "")


@pytest.mark.parametrize("text", ["", " ", " , ", ",,", "\n", "\r\n"])
def test_an_input_with_no_id_is_refused(text: str) -> None:
    """An empty list must stop the run, because a run that names no game publishes nothing."""
    code, lines, err = _games(text)
    assert code == 2
    assert lines == []
    assert "names no game" in err


@pytest.mark.parametrize("text", ["abc", "202502070", "20250207091", "2025-020709", "2025020709x"])
def test_an_id_of_another_shape_is_refused(text: str) -> None:
    """Shape only: the store names a game that does not exist."""
    code, lines, err = _games(text)
    assert code == 2
    assert lines == []
    assert f"'{text}'" in err
    assert "ten-digit" in err


def test_a_bad_id_on_a_later_line_is_still_refused() -> None:
    """A line break must not hide an id from the shape check."""
    code, lines, err = _games("2025020709\nabc")
    assert code == 2
    assert lines == []
    assert "'abc'" in err


def test_a_bad_id_stops_the_list_before_any_id_is_printed() -> None:
    """A caller must not act on a prefix of a list that holds one bad id."""
    code, lines, _ = _games("2025020709 abc 2025020710")
    assert code == 2
    assert lines == []


def test_a_repeated_game_is_refused() -> None:
    """The same game twice is a second publish of one game, which the index does not need."""
    code, lines, err = _games("2025020709,2025020709")
    assert code == 2
    assert lines == []
    assert "twice" in err


def test_a_missing_input_argument_is_refused() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]})
    assert result.returncode == 2
    assert "--input is required" in result.stderr


def test_a_second_input_argument_is_refused() -> None:
    """A second --input would silently replace the first list with a shorter one."""
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--input", "a", "--input", "b")
    assert result.returncode == 2
    assert "more than once" in result.stderr


def test_an_unknown_argument_is_refused() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--games", "2025020709")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_help_prints_the_usage() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--help")
    assert result.returncode == 0
    assert "Usage: pbp-games.sh --input TEXT" in result.stdout
