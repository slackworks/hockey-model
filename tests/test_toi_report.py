"""Tests of the ice time report and its script (#55)."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from events_support import reconciled_game
from mutation_copy import require_path
from toi_support import skater_game

from hockey_model.backtest import toi_report
from hockey_model.backtest.toi_eval import Plan
from hockey_model.backtest.toi_select import Choice
from hockey_model.player_model.toi_state import SETTINGS, Series, Settings, SkaterGame

PATH = require_path(
    Path(__file__).resolve().parents[1] / "scripts" / "research" / "toi_forecast.py"
)
_SPEC = importlib.util.spec_from_file_location("toi_forecast_script", PATH)
assert _SPEC is not None and _SPEC.loader is not None
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)

PLAN = Plan(score=(20242025, 20242025), primary=(20242025, 20242025))
SELECT = (20232024, 20232024)


def _games() -> list[SkaterGame]:
    return [
        skater_game(
            day,
            player=player,
            season=season,
            seconds=700 + 20 * player + (day % 3) * 30,
            split=(600 + 20 * player + (day % 3) * 30, 60, 40),
            group="D" if player > 12 else "F",
        )
        for season in (20212022, 20222023, 20232024, 20242025)
        for day in range(20)
        for player in range(1, 19)
    ]


def _chosen(settings: dict) -> dict:
    return {series: Choice(value, 100.0, 50) for series, value in settings.items()}


@pytest.fixture
def result(monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setattr(toi_report, "select_settings", lambda *_: _chosen(dict(SETTINGS)))
    return {"commit": "abc123", **toi_report.toi_result(_games(), PLAN, SELECT)}


def test_a_selection_that_differs_from_the_constants_stops_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = dict(SETTINGS) | {Series.PP: Settings(21, 8)}
    monkeypatch.setattr(toi_report, "select_settings", lambda *_: _chosen(other))

    with pytest.raises(RuntimeError, match="pp: chosen.*set the constants"):
        toi_report.toi_result(_games(), PLAN, SELECT)


def test_the_plan_records_the_selection_window(result: dict) -> None:
    assert result["plan"]["select"] == [20232024, 20232024]


def test_no_game_stops_the_report() -> None:
    with pytest.raises(ValueError, match="the store holds no skater game"):
        toi_report.toi_result([])


def test_a_missing_scored_season_names_it() -> None:
    games = [g for g in _games() if g.season >= 20242025]

    with pytest.raises(ValueError, match="no skater game in season 20212022"):
        toi_report.toi_result(games, Plan(score=(20212022, 20242025), primary=(20242025, 20242025)))


def test_a_missing_training_season_stops_the_report() -> None:
    games = [g for g in _games() if g.season != 20222023]

    with pytest.raises(ValueError, match="no skater game in season 20222023, which is one of"):
        toi_report.toi_result(games, PLAN, SELECT)


def test_a_series_that_the_selection_cannot_choose_stops_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        toi_report, "select_settings", lambda *_: {Series.ALL: Choice(SETTINGS[Series.ALL], 1.0, 1)}
    )

    with pytest.raises(RuntimeError, match="holds no game for ev, pp, sh"):
        toi_report.toi_result(_games(), PLAN, SELECT)


def test_the_report_names_the_plan_the_verdict_and_the_limits(result: dict) -> None:
    text = toi_report.markdown(result)

    assert "This report is exploratory." in text
    assert "Code commit: `abc123`." in text
    assert "primary seasons, 2024-25 through 2024-25" in text
    assert "- `all`: no verdict: too few games." in text
    assert "| 2024-25 | 20 | 360 | 360 (100.0%) | 20 | 0 |" in text
    assert "`scaled` is not a pregame result" in text
    assert "(too few games for an interval)" in text
    assert "| Forwards |" in text
    json.dumps(result, allow_nan=False)


def test_a_value_at_the_end_of_its_grid_is_named() -> None:
    notes = toi_report.edge_notes(
        {"all": {"half_life": 21, "prior": 0.5}, "pp": {"half_life": 3, "prior": 0}}
    )

    assert notes == [
        "- `all` chose `half_life` = 21, at an end of its grid. "
        "A value outside the grid can score better, and this run did not try one.",
        "- `pp` chose `prior` = 0, at an end of its grid.",
    ]


def test_a_missing_store_stops_the_script(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = script.main(["--db", str(tmp_path / "none.db"), "--out", str(tmp_path / "report")])

    assert code == 2
    assert "no store at" in capsys.readouterr().err


def test_the_script_reads_the_store_and_writes_both_files(
    store: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconciled_game(store)
    store.commit()
    db = Path(store.execute("PRAGMA database_list").fetchone()[2])
    read: list[int] = []

    def fake(games: list[SkaterGame]) -> dict:
        read.append(len(games))
        monkeypatch.setattr(toi_report, "select_settings", lambda *_: _chosen(dict(SETTINGS)))
        return toi_report.toi_result(_games(), PLAN, SELECT)

    monkeypatch.setattr(script, "toi_result", fake)
    monkeypatch.setattr(script, "code_commit", lambda _: "abc123")

    code = script.main(["--db", str(db), "--out", str(tmp_path / "out" / "report")])

    assert code == 0
    assert read == [36]
    numbers = json.loads((tmp_path / "out" / "report.json").read_text())
    assert numbers["commit"] == "abc123"
    assert numbers["store"]["skater_games"]["rows"] == 36
    assert (tmp_path / "out" / "report.md").read_text().startswith("# Ice time forecast")
