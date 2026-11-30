"""Tests for scripts/pbp-games.sh, which reads the game ids of one publish run (#391)."""

import os

import pytest
from report_script_support import _run


def _games(text: str) -> tuple[int, list[str], str]:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--input", text)
    return result.returncode, result.stdout.splitlines(), result.stderr


def test_one_game_prints_that_game() -> None:
    assert _games("2025020709") == (0, ["2025020709"], "")


@pytest.mark.parametrize("separator", [" ", ",", ", ", "  "])
def test_a_list_keeps_the_order_that_the_input_names(separator: str) -> None:
    """A comma, a space, and a run of spaces all separate two ids."""
    code, lines, _ = _games(f"2025020710{separator}2025020709")
    assert code == 0
    assert lines == ["2025020710", "2025020709"]


@pytest.mark.parametrize("text", ["", " ", " , ", ",,"])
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


def test_a_bad_id_stops_the_list_before_any_later_id() -> None:
    """A run must not publish the ids of a list that holds one bad id."""
    code, lines, _ = _games("2025020709 abc 2025020710")
    assert code == 2
    assert lines == ["2025020709"]


def test_a_missing_input_argument_is_refused() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]})
    assert result.returncode == 2
    assert "--input is required" in result.stderr


def test_an_unknown_argument_is_refused() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--games", "2025020709")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_help_prints_the_usage() -> None:
    result = _run("pbp-games.sh", {"PATH": os.environ["PATH"]}, "--help")
    assert result.returncode == 0
    assert "Usage: pbp-games.sh --input TEXT" in result.stdout
