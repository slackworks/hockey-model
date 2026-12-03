"""Properties of the backtest contract check, over generated reports and generated CSV files."""

import csv
import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from report_script_support import valid_backtest

from hockey_model.backtest.eligibility import SeasonCount
from hockey_model.backtest.metrics import CalibrationBin
from hockey_model.backtest.runner import HOME_RATE, RECORDED_RUNS, BacktestReport, ScoredRun
from hockey_model.backtest_contract import (
    GAMES_CSV_COLUMNS,
    backtest_payload,
    check_backtest,
    check_games_csv,
)
from hockey_model.types import HockeyModelError

NUMBER = st.floats(allow_nan=False, allow_infinity=False)
COUNT = st.integers(min_value=0, max_value=10_000)
TEXT = st.text(st.characters(codec="utf-8"), max_size=12)
NAMES = st.lists(TEXT, max_size=3).map(tuple)
BINS = st.builds(CalibrationBin, NUMBER, NUMBER, COUNT, st.none() | NUMBER, st.none() | NUMBER)
RUNS = st.builds(
    ScoredRun,
    name=st.sampled_from((HOME_RATE, *RECORDED_RUNS)),
    games=COUNT,
    log_loss=NUMBER,
    brier=NUMBER,
    calibration=st.lists(BINS, max_size=2).map(tuple),
    diff_vs_elo_ci=st.none() | st.tuples(NUMBER, NUMBER),
    mean_diff_vs_elo=st.none() | NUMBER,
)
REPORTS = st.builds(
    BacktestReport,
    candidate_features=NAMES,
    vetoed=NAMES,
    tested_features=NAMES,
    live_features=NAMES,
    validation=st.dictionaries(TEXT, st.fixed_dictionaries({"actual": NUMBER, "guess": NUMBER})),
    runs=st.lists(RUNS, max_size=3).map(tuple),
    success=st.booleans(),
    notes=NAMES,
    credits=NAMES,
    missing_inputs=st.dictionaries(TEXT, COUNT, max_size=3),
    coverage=st.lists(
        st.builds(SeasonCount, COUNT, COUNT, COUNT, st.none() | COUNT, COUNT), max_size=2
    ).map(tuple),
    eligible=st.booleans(),
    ineligible_reasons=NAMES,
    imputation=st.lists(
        st.fixed_dictionaries({"feature": TEXT, "imputed": COUNT, "total": COUNT, "share": NUMBER}),
        max_size=2,
    ).map(tuple),
)


@settings(deadline=None)
@given(REPORTS)
def test_each_report_passes_the_schema_after_a_json_round_trip(report: BacktestReport) -> None:
    check_backtest(json.loads(json.dumps(backtest_payload(report))))


@given(st.sampled_from(sorted(valid_backtest())), st.sampled_from([None, 1.5, "x"]))
def test_a_field_of_another_type_is_refused(name: str, value: object) -> None:
    try:
        check_backtest(valid_backtest(**{name: value}))
    except HockeyModelError as error:
        assert name in str(error)
    else:
        raise AssertionError(f"{name}={value!r} passed the schema")


def _passes(write: Callable[[Path], object]) -> bool:
    """Write a games CSV and check it. A refusal must name the file."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "games.csv"
        write(path)
        try:
            check_games_csv(path, [])
        except HockeyModelError as error:
            assert str(path) in str(error)
            return False
        return True


@settings(deadline=None)
@given(st.binary(max_size=200))
def test_any_bytes_pass_or_are_refused_by_name(content: bytes) -> None:
    _passes(lambda path: path.write_bytes(content))


@settings(deadline=None)
@given(st.just(list(GAMES_CSV_COLUMNS)) | st.lists(TEXT, max_size=8))
def test_only_the_exact_header_passes(header: list[str]) -> None:
    def write(path: Path) -> None:
        with path.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerow(header)

    assert _passes(write) == (header == list(GAMES_CSV_COLUMNS))
