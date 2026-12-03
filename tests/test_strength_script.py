"""Tests for the report script of the strength rates (#41)."""

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from mutation_copy import require_path
from seeding import add_game, add_team_form

PATH = require_path(
    Path(__file__).resolve().parents[1] / "scripts" / "research" / "strength_rates.py"
)
_SPEC = importlib.util.spec_from_file_location("strength_rates_script", PATH)
assert _SPEC is not None and _SPEC.loader is not None
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)

GROUPS = {
    "reconciled": {"games": 10, "penalties": 7.4, "advantage_share": 0.136},
    "incomplete": {"games": 5, "penalties": 8.03, "advantage_share": 0.146},
}
DIFFERENCE = {"mean_difference": 0.001, "interval": [-0.002, 0.004]}
ESTIMATOR = {
    "log_score": 3.9,
    "mean_forecast": 2.9,
    "mean_observed": 3.0,
    "coverage": 0.86,
    "width": 3.5,
}


def _result(strength_high: float) -> dict:
    goals = {
        "games": 200,
        "estimators": {"v1": ESTIMATOR, "strength": ESTIMATOR},
        "strength_minus_v1": {"mean_difference": -0.01, "interval": [-0.02, strength_high]},
        "strength_minus_aggregate": DIFFERENCE,
        "aggregate_minus_v1": DIFFERENCE,
    }
    wins = {
        "games": 200,
        "reference_log_loss": 0.67,
        "candidates": {
            ",".join(names): {"log_loss": 0.68, **DIFFERENCE} for names in script.CANDIDATES
        },
    }
    settings = {"window": 41, "k_ev": 29000.0, "k_st": 3000.0, "selection_log_score": 3.9}
    return {
        "commit": "abc123",
        "settings": {"strength": settings},
        "coverage": {
            "20222023": {
                "scored_games": 200,
                "fallback_games": 3,
                "fallback_no_league": 0,
                "v1_substituted": 2,
                "reference_imputed": 1,
                "strength_games": 150,
                "other_share": 0.0003,
                "excluded": {"status incomplete": 50},
            }
        },
        "goals": {"all": goals, "primary": goals},
        "wins": {"all": wins, "primary": wins},
        "balance": {
            "pooled": {**GROUPS, "penalty_difference": -0.63, "penalty_difference_se": 0.07},
            "seasons": {
                "20222023": {
                    **GROUPS,
                    "incomplete": None,
                    "penalty_difference": None,
                    "penalty_difference_se": None,
                }
            },
        },
    }


@pytest.mark.parametrize(("high", "verdict"), [(-0.001, "supported"), (0.001, "not supported")])
def test_the_verdict_needs_the_whole_interval_below_zero(high: float, verdict: str) -> None:
    text = script.markdown(_result(high))

    assert f"- Goal forecasts against `v1`: {verdict}." in text


def test_the_report_states_the_coverage_and_the_exploratory_label() -> None:
    text = script.markdown(_result(0.001))

    assert "This report is exploratory." in text
    row = "| 20222023 | 200 | 150 | 3 | 0 | 2 | 1 | 0.0300% | status incomplete: 50 |"
    assert row in text
    assert "- Win probabilities, `strength_xg,rest`: not supported." in text


def test_a_missing_store_stops_the_script(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = script.main(["--db", str(tmp_path / "none.db"), "--out", str(tmp_path / "report")])

    assert code == 2
    assert "no store at" in capsys.readouterr().err


def test_the_fingerprint_counts_each_table(store: sqlite3.Connection) -> None:
    found = script.fingerprint(store)

    assert set(found) == set(script.TABLES)
    assert found["games"] == {"rows": 0, "newest": None}


def test_a_snapshot_gives_the_rows_of_the_view(store: sqlite3.Connection) -> None:
    add_game(store, 2025020001, "2025-10-08T23:00:00.000000+00:00")
    add_team_form(store, 2025020001, "TOR", 3.0, 2.0)
    queries = [f"SELECT * FROM {view} ORDER BY game_id" for view in script.SNAPSHOTS]
    before = [store.execute(q).fetchall() for q in queries]

    script.snapshot_views(store)

    assert [store.execute(q).fetchall() for q in queries] == before
    assert before[0] and before[1]


def test_a_gain_that_the_control_matches_is_not_put_down_to_the_split() -> None:
    text = script.markdown(_result(-0.001))

    assert "is therefore not shown to come from the split." in text
    assert "split rates with league mean class times" in text


def test_a_setting_at_an_end_of_its_grid_is_named() -> None:
    chosen = {"window": 82, "k_ev": 116000.0, "k_st": 12000.0}

    (note,) = script.edge_notes({"strength": chosen})

    assert note.startswith("- `strength` chose `window` = 82, at an end of its grid.")


@pytest.mark.parametrize("name", ["run.v2", "."])
def test_an_out_name_that_would_write_another_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture, name: str
) -> None:
    db = tmp_path / "store.db"
    db.touch()

    code = script.main(["--db", str(db), "--out", str(tmp_path / name)])

    assert code == 2
    assert "with no suffix" in capsys.readouterr().err


def test_the_report_writes_both_files_beside_each_other(tmp_path: Path) -> None:
    script.write_report(_result(0.001), tmp_path / "out" / "report")

    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["report.json", "report.md"]


def test_a_number_that_json_cannot_hold_writes_no_file(tmp_path: Path) -> None:
    result = _result(0.001) | {"extra": float("nan")}

    with pytest.raises(ValueError, match="Out of range float"):
        script.write_report(result, tmp_path / "report")

    assert list(tmp_path.iterdir()) == []


def test_a_store_of_another_schema_is_refused(store: sqlite3.Connection) -> None:
    script.check_schema(store)
    store.execute("UPDATE schema_version SET version = 1")

    with pytest.raises(RuntimeError, match="schema version 1"):
        script.check_schema(store)


def test_a_folder_outside_git_gives_no_code_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    with pytest.raises(RuntimeError, match="read the code commit of"):
        script.code_commit(tmp_path)


def test_the_report_states_the_penalty_difference_of_the_two_groups() -> None:
    text = script.markdown(_result(0.001))

    assert "a reconciled game has -0.63 penalties against an incomplete one" in text
    assert "| 20222023 | 7.40 / 13.60% (10) | - |" in text
    assert "| All | 7.40 / 13.60% (10) | 8.03 / 14.60% (5) |" in text
