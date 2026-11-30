"""The budget that daily-prepare.sh passes to refresh, and the flag it leaves off at 0."""

from pathlib import Path

from report_script_support import DAY, _calls, _env, _run, store_path


def test_prepare_passes_the_budget_from_the_environment(fakes: Path, tmp_path: Path) -> None:
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), BACKFILL_BUDGET_S="60")
    _run("daily-prepare.sh", env, "--date", DAY)
    assert "uv run hockey-model refresh --backfill-from 2014-10-01 --budget-seconds 60" in _calls(
        tmp_path
    )


def test_prepare_passes_the_events_budget_from_the_environment(fakes: Path, tmp_path: Path) -> None:
    """A run after the marker reads the event backlog for the seconds that the environment names."""
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    (store_dir / "store.db.backfilled").touch()
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), EVENTS_BUDGET_S="45")
    _run("daily-prepare.sh", env, "--date", DAY)
    assert "uv run hockey-model refresh --events-budget-seconds 45" in _calls(tmp_path)


def test_prepare_leaves_the_events_budget_flag_off_at_zero(fakes: Path, tmp_path: Path) -> None:
    """A budget of 0 reads no backlog game, so the flag must not reach the refresh (#395)."""
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    (store_dir / "store.db.backfilled").touch()
    env = _env(fakes, tmp_path, HOCKEY_MODEL_DB=str(store_path(tmp_path)), EVENTS_BUDGET_S="0")
    result = _run("daily-prepare.sh", env, "--date", DAY)
    assert result.returncode == 0
    assert "uv run hockey-model refresh --events-budget-seconds" not in _calls(tmp_path)
    assert "uv run hockey-model refresh" in _calls(tmp_path)
