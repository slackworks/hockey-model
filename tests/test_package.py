"""Harness smoke test: the package imports and exposes its version."""

import tomllib
from pathlib import Path

import hockey_model

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _project_version() -> str:
    """Return project.version from pyproject.toml, with the file named in every failure."""
    try:
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise AssertionError(f"cannot read {PYPROJECT}: {exc}") from exc
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    if not isinstance(version, str):
        raise AssertionError(f"{PYPROJECT} has no string project.version")
    return version


def test_package_exposes_version() -> None:
    # Every PR bumps the version, so the test reads it from the one source.
    version = _project_version()
    assert hockey_model.__version__ == version, (
        f"installed version {hockey_model.__version__} is not {PYPROJECT}'s "
        f"project.version {version}; run uv lock and uv sync"
    )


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
