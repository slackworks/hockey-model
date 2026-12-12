"""Tests for model report version 1, built from a seeded store (#452)."""

import json
import sqlite3
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from seeding import (
    FETCHED,
    add_game,
    add_goalie,
    add_starter_read,
    add_team_form,
    artifact,
    utc,
)

from hockey_model import cli
from hockey_model.daily_report import (
    build_report,
    inputs_sha256,
    model_identity,
    report_json,
)
from hockey_model.game import (
    GoalieStart,
    MissingKind,
    StarterSource,
    StarterStatus,
    TrainingMembership,
)
from hockey_model.game_model.features import GoalieMode
from hockey_model.game_model.logistic import ELO_ONLY, FitDiagnostics, LogisticFit
from hockey_model.game_model.nhl_model import (
    LEAGUE_DEFAULT_NOTE,
    LEAGUE_GOALS,
    NhlGameModel,
)
from hockey_model.json_hash import json_sha256
from hockey_model.json_schema import packaged_schema
from hockey_model.model_report import (
    MODEL_REPORT_SCHEMA_FILE,
    NOTE_LIMIT,
    ReportNoteKind,
    build_model_report,
    check_model_report,
    game_content_sha256,
    model_report_file,
    write_model_report,
)
from hockey_model.sources.nhl import score_day_url
from hockey_model.store.db import connect
from hockey_model.store.source_reads import SCORES, record_read
from hockey_model.types import HockeyModelError, Player, Slot

DAY = date(2026, 1, 20)
NOW = utc("2026-01-20T12:00")
START = "2026-01-20T23:00"


def _covariant_fit() -> LogisticFit:
    """A fit of the Elo alone with a covariance, so it gives a win interval."""
    diagnostics = FitDiagnostics(
        iterations=1,
        objective=0.0,
        gradient_norm=0.0,
        condition=1.0,
        l2=1.0,
        means={"elo_logit": 0.0},
        scales={"elo_logit": 1.0},
        stop_reason="converged",
        covariance=((0.04, 0.0), (0.0, 0.09)),
    )
    return LogisticFit((), 0.0, 1.0, {}, diagnostics)


REST_FIT = LogisticFit(("xg_form", "rest"), 0.0, 1.0, {"xg_form": 0.5, "rest": 0.1})


def _build(
    store: sqlite3.Connection,
    fit: LogisticFit = ELO_ONLY,
    *,
    now: datetime = NOW,
    mode: GoalieMode = GoalieMode.READS,
    code_sha: str | None = None,
) -> dict[str, Any]:
    model = NhlGameModel(store, artifact(fit), mode)
    return build_model_report(model, DAY, now=now, code_sha=code_sha)


def _seed(store: sqlite3.Connection) -> None:
    """Two earlier games with form and starters, and one game on the day."""
    add_game(store, 1, "2026-01-10T23:00", "TOR", "MTL")
    add_game(store, 2, "2026-01-11T23:00", "BOS", "MTL")
    add_team_form(store, 1, "TOR", 3.5, 2.0)
    add_team_form(store, 2, "BOS", 2.0, 3.0)
    add_goalie(store, 1, "TOR", 31, "Toronto Keeper")
    add_goalie(store, 2, "BOS", 41, "Boston Keeper")
    add_game(store, 10, START, "TOR", "BOS", state="FUT")


def _only_game(report: dict[str, Any]) -> dict[str, Any]:
    (game,) = report["games"]
    return game


def _kinds(game: dict[str, Any], team: str | None = None) -> set[str]:
    return {m["kind"] for m in game["missing"] if team is None or m["team"] == team}


def test_a_day_with_no_games_is_a_valid_report(store: sqlite3.Connection) -> None:
    report = _build(store)
    assert report["games"] == []
    assert report["schema_version"] == 1
    assert report["date"] == "2026-01-20"
    check_model_report(report)


def test_report_holds_the_numbers_of_each_block(store: sqlite3.Connection) -> None:
    _seed(store)
    report = _build(store, _covariant_fit())
    check_model_report(report)
    game = _only_game(report)
    assert (game["game_id"], game["season"], game["game_type"]) == (10, 20252026, 2)
    assert (game["home"], game["away"], game["state"]) == ("TOR", "BOS", "FUT")
    assert game["as_of"] == report["generated_at"]
    assert game["made_after_start"] is False
    assert game["skipped"] is None
    win = game["win"]
    assert win["home"] + win["away"] == pytest.approx(1.0)
    assert win["interval"]["home_low"] <= win["home"] <= win["interval"]["home_high"]
    assert game["expected_goals"]["basis"] == "recent_form"
    # Each side is the mean of its own attack and the defence of the other side.
    assert game["expected_goals"]["home"] == pytest.approx((3.5 + 3.0) / 2)
    assert game["expected_goals"]["away"] == pytest.approx((2.0 + 2.0) / 2)
    assert game["training"]["membership"] == "in_sample"
    for later_block in ("score", "team_context", "skaters"):
        assert later_block not in game


# docs/design/model-report.md, "Move a reader from the daily report", holds the same field map.
_SAME_TOP = (
    "schema_version",
    "date",
    "generated_at",
    "level",
    "credits",
    "training_gaps",
    "limitations",
    "score_day",
)
_SAME_GAME = (
    "game_id",
    "home",
    "away",
    "start_utc",
    "state",
    "skipped",
    "made_after_start",
    "missing",
    "degraded_inputs",
    "training",
)


_CODE_SHA = "a" * 40


def _as_daily_note(note: dict[str, Any]) -> dict[str, Any] | None:
    """Return the daily report form of a note, or None when the daily report has no such note."""
    # ``league_default`` marks two notes, and the daily report has the expected-goals one.
    if note["note"] == LEAGUE_DEFAULT_NOTE:
        return {**note, "kind": MissingKind.XG_FORM.value}
    return None if note["kind"] in {kind.value for kind in ReportNoteKind} else note


def _as_daily_game(game: dict[str, Any]) -> dict[str, Any]:
    """Return the daily report entry that a reader makes from a model report entry."""
    # The schema gives a game all three fields of ``win``, or a null ``win``.
    win = game["win"] or {"home": None, "away": None, "interval": None}
    return {
        **{name: game[name] for name in _SAME_GAME},
        "missing": list(filter(None, map(_as_daily_note, game["missing"]))),
        # The daily report predicts no skipped game, so it never calls one late.
        "made_after_start": game["made_after_start"] and game["skipped"] is None,
        "home_win": win["home"],
        "away_win": win["away"],
        "win_interval": win["interval"],
    }


@pytest.mark.parametrize("fit", [REST_FIT, _covariant_fit()], ids=["no_interval", "interval"])
@pytest.mark.parametrize("now", [NOW, utc("2026-01-21T01:00")], ids=["pregame", "late"])
def test_a_daily_report_reader_finds_each_field_in_the_model_report(
    store: sqlite3.Connection, fit: LogisticFit, now: datetime
) -> None:
    _seed(store)
    add_game(store, 11, START, "MTL", "NYR", state="PPD")
    # Neither team has an earlier game, so the league average stands in for its form.
    add_game(store, 12, START, "VAN", "SEA", state="FUT")
    record_read(store, SCORES, score_day_url(DAY), utc("2026-01-20T11:00"))
    model = NhlGameModel(store, artifact(fit))
    identity = model_identity(model.artifact.fit, _CODE_SHA, model.artifact)
    daily = report_json(replace(build_report(store, model, DAY, now=now), model=identity))
    report = build_model_report(model, DAY, now=now, code_sha=_CODE_SHA)

    check_model_report(report)
    # The store reaches these fields, so an equal empty value cannot pass the comparison.
    assert daily["score_day"] is not None
    assert bool(daily["games"][-1]["degraded_inputs"]) == bool(fit.features)

    # The two daily fields with no counterpart in the model report.
    del daily["inputs_sha256"], daily["model"]["provenance"]
    assert {
        **{name: report[name] for name in _SAME_TOP},
        "model": report["models"]["win"],
        "games": [_as_daily_game(game) for game in report["games"]],
    } == daily


def test_inputs_hold_only_the_features_that_the_fit_reads(store: sqlite3.Connection) -> None:
    _seed(store)
    # TOR rested two days, and BOS has the cap of four.
    add_game(store, 3, "2026-01-18T23:00", "TOR", "MTL")
    inputs = _only_game(_build(store, REST_FIT))["inputs"]
    assert sorted(inputs["features"]) == ["rest", "xg_form"]
    assert inputs["features"]["rest"] == pytest.approx(-2.0)
    assert inputs["features"]["xg_form"] == pytest.approx(3.5 / 5.5 - 2.0 / 5.0)
    assert isinstance(inputs["elo_logit"], float)


def test_an_elo_only_fit_has_no_feature_and_no_interval(store: sqlite3.Connection) -> None:
    _seed(store)
    report = _build(store)
    check_model_report(report)
    game = _only_game(report)
    assert game["inputs"]["features"] == {}
    assert game["win"]["interval"] is None
    notes = [m for m in game["missing"] if m["kind"] == "block_unavailable"]
    assert [(m["team"], m["note"].split(":")[0]) for m in notes] == [(None, "win.interval")]


def test_a_team_with_no_earlier_game_marks_the_league_default(store: sqlite3.Connection) -> None:
    add_game(store, 10, START, "TOR", "BOS", state="FUT")
    game = _only_game(_build(store))
    assert game["expected_goals"]["home"] == LEAGUE_GOALS
    assert "league_default" in _kinds(game, "TOR")
    assert "league_default" in _kinds(game, "BOS")


def test_measured_expected_goals_carry_no_league_default(store: sqlite3.Connection) -> None:
    _seed(store)
    assert "league_default" not in _kinds(_only_game(_build(store)))


def test_a_guessed_starter_has_no_read_time_and_no_start_chance(
    store: sqlite3.Connection,
) -> None:
    _seed(store)
    goalies = _only_game(_build(store))["goalies"]
    assert goalies["home"] == [
        {
            "nhl_id": 31,
            "name": "Toronto Keeper",
            "status": "unknown",
            "source": "model_guess",
            "read_at": None,
            "start_probability": None,
            "team_win_if_starts": None,
        }
    ]
    assert [g["nhl_id"] for g in goalies["away"]] == [41]


def _read(store: sqlite3.Connection, name: str, status: str, hour: int, source: str) -> None:
    add_starter_read(store, 10, "TOR", source, name, status, fetched_at=f"2026-01-20T{hour:02}:00")


@pytest.mark.parametrize(
    ("reads", "expected_hour"),
    [
        # A later read of the same value does not move the time.
        ([("Toronto Keeper", "likely", 8), ("Toronto Keeper", "likely", 10)], 8),
        # A change and a change back starts a new time.
        (
            [
                ("Toronto Keeper", "likely", 7),
                ("Other Keeper", "likely", 8),
                ("Toronto Keeper", "likely", 9),
                ("Toronto Keeper", "likely", 10),
            ],
            9,
        ),
        # A change of status starts a new time.
        ([("Toronto Keeper", "likely", 8), ("Toronto Keeper", "confirmed", 10)], 10),
        # The first confirmed read keeps its time.
        ([("Toronto Keeper", "confirmed", 8), ("Toronto Keeper", "confirmed", 10)], 8),
    ],
)
def test_read_at_is_the_first_read_of_the_value(
    store: sqlite3.Connection, reads: list[tuple[str, str, int]], expected_hour: int
) -> None:
    _seed(store)
    add_goalie(store, 2, "TOR", 32, "Other Keeper", started=False)
    for name, status, hour in reads:
        _read(store, name, status, hour, "espn")
    (goalie,) = _only_game(_build(store))["goalies"]["home"]
    assert goalie["name"] == "Toronto Keeper"
    assert goalie["source"] == "espn"
    assert goalie["read_at"] == f"2026-01-20T{expected_hour:02}:00:00.000000+00:00"


def test_read_at_of_a_source_ignores_the_reads_of_another(store: sqlite3.Connection) -> None:
    _seed(store)
    _read(store, "Toronto Keeper", "likely", 7, "espn")
    _read(store, "Toronto Keeper", "likely", 9, "daily_faceoff")
    (goalie,) = _only_game(_build(store))["goalies"]["home"]
    assert (goalie["source"], goalie["read_at"][11:13]) == ("daily_faceoff", "09")


def test_a_side_with_no_candidate_is_empty_with_a_reason(store: sqlite3.Connection) -> None:
    add_game(store, 10, START, "TOR", "BOS", state="FUT")
    game = _only_game(_build(store))
    assert game["goalies"] == {"home": [], "away": []}
    assert "goalie_unknown" in _kinds(game, "TOR")


def test_a_late_build_takes_the_inputs_of_the_start(store: sqlite3.Connection) -> None:
    _seed(store)
    report = _build(store, now=utc("2026-01-21T03:00"))
    game = _only_game(report)
    assert game["made_after_start"] is True
    assert game["as_of"] == game["start_utc"]
    assert "late_run" in _kinds(game)
    check_model_report(report)


def test_a_postponed_game_has_a_reason_and_null_blocks(store: sqlite3.Connection) -> None:
    add_game(store, 10, START, "TOR", "BOS", state="PPD")
    report = _build(store)
    check_model_report(report)
    game = _only_game(report)
    assert game["skipped"] == "game is postponed (state PPD); no prediction"
    for block in ("win", "expected_goals", "inputs", "goalies", "training"):
        assert game[block] is None
    assert game["missing"] == []
    assert game["made_after_start"] is False


def test_the_header_names_the_win_model(store: sqlite3.Connection) -> None:
    _seed(store)
    report = _build(store, REST_FIT, code_sha="a" * 40)
    win = report["models"]["win"]
    assert sorted(report["models"]) == ["win"]
    assert win["features"] == ["xg_form", "rest"]
    assert win["code_sha"] == "a" * 40
    assert len(win["version"]) == 16
    assert len(win["fit_sha256"]) == 64
    assert report["level"] == 0.8
    assert any("MoneyPuck" in credit for credit in report["credits"])
    assert any("MoneyPuck" in note for note in report["limitations"])
    assert report["training_gaps"] == []


def test_the_content_hash_ignores_the_time_of_the_build(store: sqlite3.Connection) -> None:
    _seed(store)
    _read(store, "Toronto Keeper", "likely", 8, "espn")
    first = _only_game(_build(store))
    later = _only_game(_build(store, now=utc("2026-01-20T13:00")))
    assert first["as_of"] != later["as_of"]
    assert first["content_sha256"] == later["content_sha256"]


def test_the_content_hash_is_the_hash_of_the_entry(store: sqlite3.Connection) -> None:
    _seed(store)
    game = _only_game(_build(store))
    hashed = deepcopy(game)
    del hashed["content_sha256"], hashed["as_of"], hashed["state"]
    for side in hashed["goalies"].values():
        for goalie in side:
            del goalie["read_at"]
    # No note of this store holds an age, so the plain hash of the rest is the content hash.
    assert not any("hours old" in note["note"] for note in hashed["missing"])
    assert json_sha256(hashed) == game["content_sha256"]


def test_a_starter_with_no_nhl_id_is_left_out_with_a_note(
    store: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every stored player has an NHL id, so the model boundary supplies one that does not.
    _seed(store)
    player = Player("x:1", None, None, "No Id Keeper", frozenset({Slot.G}), "TOR")
    start = GoalieStart(player, StarterStatus.LIKELY, StarterSource.ESPN, NOW)
    monkeypatch.setattr(NhlGameModel, "starter", lambda *_: start)
    report = _build(store)
    check_model_report(report)
    game = _only_game(report)
    assert game["goalies"] == {"home": [], "away": []}
    assert "no_nhl_id" in _kinds(game, "TOR")
    assert "no_nhl_id" in _kinds(game, "BOS")


def _entry(**changes: Any) -> dict[str, Any]:
    goalie = {"nhl_id": 1, "name": "A", "read_at": "t1"}
    entry = {
        "game_id": 1,
        "as_of": "t1",
        "content_sha256": "0",
        "state": "FUT",
        "win": {"home": 0.5},
        "goalies": {"home": [goalie], "away": []},
        "missing": [{"kind": "stale_source", "team": None, "note": "espn: read 3 hours old"}],
    }
    return {**entry, **changes}


@given(age=st.integers(min_value=0, max_value=10**6), stamp=st.text(max_size=20))
def test_the_content_hash_ignores_ages_and_read_times(age: int, stamp: str) -> None:
    changed = _entry(
        as_of=stamp,
        content_sha256=stamp,
        goalies={"home": [{"nhl_id": 1, "name": "A", "read_at": stamp}], "away": []},
        missing=[{"kind": "stale_source", "team": None, "note": f"espn: read {age} hours old"}],
    )
    assert game_content_sha256(changed) == game_content_sha256(_entry())


@pytest.mark.parametrize("state", ["PRE", "LIVE", "OFF"])
def test_the_content_hash_ignores_the_game_state(state: str) -> None:
    assert game_content_sha256(_entry(state=state)) == game_content_sha256(_entry())


def test_a_game_state_change_alone_keeps_the_content_hash(store: sqlite3.Connection) -> None:
    _seed(store)
    before = _only_game(_build(store))
    # A newer read of the schedule moves the game to its pre-game state.
    add_game(store, 10, START, "TOR", "BOS", state="PRE", fetched_at=FETCHED + timedelta(hours=1))
    after = _only_game(_build(store, now=utc("2026-01-20T13:00")))
    assert (before["state"], after["state"]) == ("FUT", "PRE")
    assert after["content_sha256"] == before["content_sha256"]


@pytest.mark.parametrize(
    "changes",
    [
        {"win": {"home": 0.6}},
        {"goalies": {"home": [{"nhl_id": 2, "name": "A", "read_at": "t1"}], "away": []}},
        {"goalies": None},
        {"missing": []},
    ],
)
def test_the_content_hash_covers_every_other_value(changes: dict[str, Any]) -> None:
    assert game_content_sha256(_entry(**changes)) != game_content_sha256(_entry())


def test_the_file_is_named_by_the_build_time_and_passes_the_schema(
    store: sqlite3.Connection, tmp_path: Path
) -> None:
    _seed(store)
    report = _build(store)
    assert model_report_file(report) == "model-report-2026-01-20-120000Z.json"
    path = write_model_report(report, tmp_path / "out")
    assert path == tmp_path / "out" / model_report_file(report)
    assert json.loads(path.read_text(encoding="utf-8")) == report


def test_a_file_of_a_build_is_never_replaced(store: sqlite3.Connection, tmp_path: Path) -> None:
    _seed(store)
    report = _build(store)
    path = write_model_report(report, tmp_path)
    before = path.read_bytes()
    assert write_model_report(report, tmp_path) == path
    changed = {**report, "limitations": ["another"]}
    with pytest.raises(HockeyModelError, match="never replaced"):
        write_model_report(changed, tmp_path)
    assert path.read_bytes() == before


@pytest.mark.parametrize("block", ["win", "expected_goals", "inputs", "goalies"])
def test_a_report_that_lost_a_block_writes_no_file(
    store: sqlite3.Connection, tmp_path: Path, block: str
) -> None:
    _seed(store)
    report = _build(store)
    del report["games"][0][block]
    out = tmp_path / "out"
    with pytest.raises(HockeyModelError, match=block):
        write_model_report(report, out)
    assert not out.exists()


def _defs(file_name: str) -> dict[str, Any]:
    return packaged_schema(file_name)["$defs"]


def test_a_day_that_was_never_read_says_so(store: sqlite3.Connection) -> None:
    _seed(store)
    report = _build(store)
    assert report["score_day"] is None
    check_model_report(report)


def test_a_good_score_read_of_the_day_is_named(store: sqlite3.Connection) -> None:
    _seed(store)
    record_read(store, SCORES, score_day_url(DAY), utc("2026-01-20T11:00"))
    report = _build(store)
    assert report["score_day"] == {"read_at": "2026-01-20T11:00:00.000000+00:00"}
    check_model_report(report)


@pytest.mark.parametrize("name", ["instant", "sha256", "score_day"])
def test_shared_definitions_equal_those_of_the_daily_report(name: str) -> None:
    assert _defs(MODEL_REPORT_SCHEMA_FILE)[name] == _defs("daily_report.schema.json")[name]


def test_date_and_level_equal_those_of_the_daily_report() -> None:
    model = packaged_schema(MODEL_REPORT_SCHEMA_FILE)
    daily = packaged_schema("daily_report.schema.json")["properties"]
    assert model["$defs"]["date"] == daily["date"]
    assert model["properties"]["level"] == daily["level"]


def test_note_kinds_are_the_missing_kinds_and_the_report_kinds() -> None:
    kinds = _defs(MODEL_REPORT_SCHEMA_FILE)["note_kind"]["enum"]
    assert kinds == [k.value for k in MissingKind] + [k.value for k in ReportNoteKind]
    daily = _defs("daily_report.schema.json")["missing_kind"]["enum"]
    assert kinds[: len(daily)] == daily


def test_enums_equal_those_of_the_game_types() -> None:
    defs = _defs(MODEL_REPORT_SCHEMA_FILE)
    goalie = defs["goalie"]["properties"]
    assert goalie["status"]["enum"] == [s.value for s in StarterStatus]
    assert goalie["source"]["enum"] == [s.value for s in StarterSource]
    training = defs["game"]["properties"]["training"]["properties"]
    assert training["membership"]["enum"] == [m.value for m in TrainingMembership]


def test_training_and_interval_keys_equal_those_of_the_daily_report() -> None:
    model = _defs(MODEL_REPORT_SCHEMA_FILE)
    daily = _defs("daily_report.schema.json")["game"]["properties"]
    assert model["game"]["properties"]["training"] == daily["training"]
    interval = model["win"]["properties"]["interval"]
    assert interval["required"] == daily["win_interval"]["required"]


def test_the_command_writes_one_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "store.db"
    conn = connect(db)
    add_game(conn, 1, "2015-10-10T23:00", season=20152016)
    add_game(conn, 10, START, "TOR", "BOS", state="FUT")
    conn.commit()
    conn.close()
    monkeypatch.setenv("HOCKEY_MODEL_DB", str(db))
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    fit = ["fit", "--through-season", "20152016", "--features", "", "--label", "live"]
    assert cli.main(fit) == 0
    capsys.readouterr()
    out = tmp_path / "out"
    assert cli.main(["model-report", "--date", "2026-01-20", "--out-dir", str(out)]) == 0
    printed = json.loads(capsys.readouterr().out)
    (path,) = out.iterdir()
    assert printed == {"date": "2026-01-20", "games": 1, "file": str(path)}
    report = json.loads(path.read_text(encoding="utf-8"))
    check_model_report(report)
    assert report["models"]["win"]["code_sha"] == "b" * 40


@pytest.mark.parametrize("name", ["Other Keeper", "Toronto Keeper"])
def test_a_source_that_withdraws_its_goalie_is_flagged(
    store: sqlite3.Connection, name: str
) -> None:
    _seed(store)
    add_goalie(store, 2, "TOR", 32, "Other Keeper", started=False)
    _read(store, "Toronto Keeper", "likely", 8, "daily_faceoff")
    before = _only_game(_build(store))
    _read(store, name, "unknown", 10, "daily_faceoff")
    game = _only_game(_build(store))
    (goalie,) = game["goalies"]["home"]
    assert (goalie["name"], goalie["status"]) == ("Toronto Keeper", "likely")
    assert "goalie_conflict" not in _kinds(before, "TOR")
    assert "goalie_conflict" in _kinds(game, "TOR")
    assert game["content_sha256"] != before["content_sha256"]
    # The same read again changes nothing.
    _read(store, name, "unknown", 11, "daily_faceoff")
    assert _only_game(_build(store))["content_sha256"] == game["content_sha256"]


def test_a_read_that_names_no_goalie_ends_the_run(store: sqlite3.Connection) -> None:
    _seed(store)
    _read(store, "Toronto Keeper", "likely", 8, "daily_faceoff")
    add_starter_read(
        store, 10, "TOR", "daily_faceoff", None, "unknown", fetched_at="2026-01-20T09:00"
    )
    _read(store, "Toronto Keeper", "likely", 10, "daily_faceoff")
    (goalie,) = _only_game(_build(store))["goalies"]["home"]
    assert goalie["read_at"] == "2026-01-20T10:00:00.000000+00:00"


def test_a_source_that_drops_its_goalie_is_flagged(store: sqlite3.Connection) -> None:
    _seed(store)
    _read(store, "Toronto Keeper", "likely", 8, "daily_faceoff")
    before = _only_game(_build(store))
    add_starter_read(
        store, 10, "TOR", "daily_faceoff", None, "unknown", fetched_at="2026-01-20T09:00"
    )
    game = _only_game(_build(store))
    (goalie,) = game["goalies"]["home"]
    assert goalie["read_at"] == "2026-01-20T08:00:00.000000+00:00"
    assert "goalie_conflict" not in _kinds(before, "TOR")
    assert "goalie_conflict" in _kinds(game, "TOR")
    dropped = next(m["note"] for m in game["missing"] if m["kind"] == "goalie_conflict")
    assert "names no goalie" in dropped


def test_a_postponed_game_built_after_its_start_is_late(store: sqlite3.Connection) -> None:
    add_game(store, 10, START, "TOR", "BOS", state="PPD")
    game = _only_game(_build(store, now=utc("2026-01-21T03:00")))
    assert game["made_after_start"] is True
    assert game["as_of"] == game["start_utc"]


def test_a_team_with_no_earlier_game_flags_its_start_rating(
    store: sqlite3.Connection,
) -> None:
    add_game(store, 1, "2026-01-10T23:00", "TOR", "MTL")
    add_game(store, 10, START, "TOR", "BOS", state="FUT")
    game = _only_game(_build(store))
    rated = [m["team"] for m in game["missing"] if m["note"].startswith("inputs.elo_logit")]
    assert rated == ["BOS"]


@pytest.mark.parametrize("level", [0.0, 1.0, 1.5, float("nan")])
def test_a_level_outside_the_open_interval_is_refused(
    store: sqlite3.Connection, level: float
) -> None:
    model = NhlGameModel(store, artifact(ELO_ONLY))
    with pytest.raises(HockeyModelError, match="level must be inside"):
        build_model_report(model, DAY, now=NOW, code_sha=None, level=level)


def test_one_league_default_is_one_note(store: sqlite3.Connection) -> None:
    add_game(store, 10, START, "TOR", "BOS", state="FUT")
    notes = [(m["team"], m["note"]) for m in _only_game(_build(store))["missing"]]
    assert len(notes) == len(set(notes))
    defaults = [team for team, note in notes if note.endswith("goals is used")]
    assert defaults == ["TOR", "BOS"]


def test_a_long_feed_name_does_not_fail_the_report(store: sqlite3.Connection) -> None:
    _seed(store)
    _read(store, "A " + "b" * 700, "likely", 8, "espn")
    report = _build(store)
    check_model_report(report)
    long = [m["note"] for m in _only_game(report)["missing"] if len(m["note"]) > 400]
    assert long and all(len(note) == NOTE_LIMIT and note.endswith("...") for note in long)


def test_the_note_limit_is_that_of_the_schema() -> None:
    game = _defs(MODEL_REPORT_SCHEMA_FILE)["game"]["properties"]
    assert game["missing"]["items"]["properties"]["note"]["maxLength"] == NOTE_LIMIT


@pytest.mark.parametrize("changes", [{"date": "../../x"}, {"generated_at": "../../../etc"}])
def test_a_file_name_refuses_a_value_that_is_not_a_time(changes: dict[str, str]) -> None:
    report = {"date": "2026-01-20", "generated_at": "2026-01-20T12:00:00.000000+00:00"}
    with pytest.raises(ValueError):
        model_report_file({**report, **changes})


@pytest.mark.parametrize(
    ("status", "names"),
    [
        ("confirmed", ("Toronto Keeper", "Other Keeper")),
        ("likely", ("Toronto Keeper", "Other Keeper")),
        ("likely", ("Nobody Here", "Nobody Here")),
    ],
    ids=["two confirmed goalies", "two likely goalies", "one unknown name"],
)
def test_a_repeated_read_adds_no_note_and_changes_no_hash(
    store: sqlite3.Connection, status: str, names: tuple[str, str]
) -> None:
    _seed(store)
    add_goalie(store, 2, "TOR", 32, "Other Keeper", started=False)
    model = NhlGameModel(store, artifact(ELO_ONLY))

    def round_of_reads(hour: int) -> tuple[dict[str, Any], str]:
        _read(store, names[0], status, hour, "espn")
        _read(store, names[1], status, hour + 1, "daily_faceoff")
        daily = inputs_sha256(build_report(store, model, DAY, now=NOW))
        return _only_game(_build(store)), daily

    first, first_daily = round_of_reads(7)
    second, second_daily = round_of_reads(9)
    assert second["missing"] == first["missing"]
    assert second["content_sha256"] == first["content_sha256"]
    assert second_daily == first_daily
