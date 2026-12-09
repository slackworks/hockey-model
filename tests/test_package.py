"""Harness smoke test: the package imports and exposes its version."""

import tomllib
from pathlib import Path

import hockey_model

PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"


def test_package_exposes_version() -> None:
    # Every PR bumps the version, so the test reads it from the one source.
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    assert hockey_model.__version__ == project["version"]


def test_public_names_are_exported() -> None:
    expected = {
        "Player",
        "Roster",
        "Projection",
        "Catalog",
        "project_player",
        "project_team",
        "matchup",
        "playoff_probability",
        "nhl_roster",
    }
    assert expected <= set(hockey_model.__all__)
