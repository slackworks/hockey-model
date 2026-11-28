"""Experiment checker: validate records and enforce the registry rules.

``hockey-model experiments check`` prints JSON validated against
``CHECK_OUTPUT_SCHEMA`` in ``schemas.py``. It fails when a record is invalid, when
a field other than ``status`` and ``result`` changed since the commit that
registered the record, or when a result names a per-game CSV whose hash no longer
matches the file.

``hockey-model experiments run`` scores one record. A confirmation record scores
only its cohort and runs once.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import TypedDict

from hockey_model.backtest.game_records import GameRecord, write_game_records
from hockey_model.backtest.runner import BacktestReport, run_backtest
from hockey_model.experiments.cohort import (
    floor_notes,
    plan_for,
    require_cohort_size,
    require_scored_cohort,
    require_spent_games,
)
from hockey_model.experiments.history import (
    check_immutable_fields,
    check_one_shot,
    registration_commit,
)
from hockey_model.experiments.kind import validate_kind
from hockey_model.experiments.looks import CONFIRMATION, look_problem
from hockey_model.experiments.models import (
    CONSUMER,
    STATUS_INCONCLUSIVE,
    STATUS_PROMOTED,
    STATUS_REGISTERED,
    STATUS_REJECTED,
    STATUS_WITHDRAWN,
    ExperimentRecord,
    confirmation_result,
    validate_against_schema,
)
from hockey_model.experiments.registry import (
    REGISTRY_DIR_NAME,
    RESULTS_DIR_NAME,
    get_record,
    list_records,
    registry_dir,
    results_dir,
)
from hockey_model.experiments.registry_checks import (
    registry_errors,
    registry_notes,
    registry_overlaps,
)
from hockey_model.experiments.schemas import CHECK_OUTPUT_SCHEMA
from hockey_model.experiments.spend import spent_floor
from hockey_model.experiments.status import (
    confirmation_status,
    inconclusive_notes,
    interval_of,
    require_interval,
    require_run_interval,
    status_problem,
)
from hockey_model.experiments.withdrawn import check_withdrawn
from hockey_model.game_model.features import feature_name_problem
from hockey_model.game_model.seasons import exploration_plan, scored_label
from hockey_model.store.timestamps import iso_utc
from hockey_model.types import HockeyModelError


class CheckEntry(TypedDict, total=False):
    """One record's check result, as the checker prints it."""

    id: str
    status: str
    valid: bool
    error: str
    immutability: str
    registration_commit: str
    has_result: bool


class CheckOutput(TypedDict):
    """The whole check run: whether every record passed, and each record's entry."""

    ok: bool
    records: list[CheckEntry]
    errors: list[str]
    notes: list[str]


class RunPayload(TypedDict, total=False):
    """What one experiment run reports."""

    ok: bool
    record_id: str
    status: str
    cohort: str
    scored: str
    notes: list[str]
    games_out: str


class GameExport(TypedDict):
    """One scored game, for the per-game export."""

    game_id: int
    start: str
    home: str
    away: str
    run: str
    home_win_prob: float
    home_won: bool


def check_all(repo_root: Path | None = None) -> CheckOutput:
    """Check every record in the registry.

    Returns ``ok``, the entry for every record, and the error messages.
    """
    root = repo_root or Path.cwd()
    if not registry_dir(root).is_dir():
        raise HockeyModelError(
            f"no experiment registry at {registry_dir(root)}; run the command from the "
            "repository root"
        )
    results: list[CheckEntry] = []
    ids = list_records(root)
    errors = registry_errors(ids, root)
    errors.extend(registry_overlaps(lambda record_id: get_record(record_id, root), ids))

    for record_id in ids:
        try:
            results.append(_check_one(record_id, root))
        except HockeyModelError as exc:
            errors.append(f"{record_id}: {exc}")
            results.append({"id": record_id, "valid": False, "error": str(exc)})

    output: CheckOutput = {
        "ok": len(errors) == 0,
        "records": results,
        "errors": errors,
        "notes": registry_notes(root),
    }
    validate_against_schema(output, CHECK_OUTPUT_SCHEMA, "CHECK_OUTPUT_SCHEMA")
    return output


def run_experiment(
    record_id: str,
    conn: sqlite3.Connection,
    games_out: Path | None = None,
    repo_root: Path | None = None,
    workers: int = 1,
) -> tuple[RunPayload, list[GameExport]]:
    """Run one backtest for one experiment record.

    A confirmation record refuses when its status is not registered, when its
    cohort holds fewer than ``min_games`` games, or when it already has a result.
    It scores only cohort games, writes the status and the result back to the
    record, and writes the per-game CSV.

    An exploration record may run again and again, and its notes say the run is
    exploratory.
    """
    root = repo_root or Path.cwd()
    record = get_record(record_id, root)
    validate_kind(record)
    if record.status == STATUS_WITHDRAWN:
        raise HockeyModelError(
            f"experiment {record.id!r}: status is 'withdrawn'; a withdrawn record never runs, "
            "so register a new record"
        )
    if record.cohort == CONSUMER:
        raise HockeyModelError(
            f"experiment {record.id!r}: a consumer look runs in another repository; hockey-model "
            "registers the games and the protocol it reads, and never runs it. Run a "
            "confirmation record, or read the record as the frozen protocol"
        )

    cohort_games = 0
    plan_notes: list[str] = []
    if record.cohort == CONFIRMATION:
        _check_confirmation_can_run(record)
        _check_look(record, root)
        floor = spent_floor(_all_records(root), record.id)
        plan = plan_for(record, floor)
        plan_notes = floor_notes(record, plan)
        require_spent_games(conn, record, floor)
        cohort_games = require_cohort_size(conn, record, plan)
    else:
        plan = exploration_plan()

    report, game_records = run_backtest(
        conn, plan, candidates=record.candidate_features, workers=workers
    )
    # The checks come before any write, so a refused run leaves no file behind.
    if record.cohort == CONFIRMATION:
        model = require_run_interval(record, report)
        require_scored_cohort(record, model.games, cohort_games)
    # The caller's export goes first. A write failure then leaves the look unspent.
    if games_out is not None:
        write_game_records(games_out, game_records)

    if record.cohort == CONFIRMATION:
        csv_path = results_dir(root) / f"{record.id}-games.csv"
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        write_game_records(csv_path, game_records)
        updated = record_with_result(record, report, csv_path, root)
        updated.save(registry_dir(root) / f"{updated.id}.json")
        notes = report.notes + tuple(plan_notes) + inconclusive_notes(updated)
    else:
        updated = record
        notes = report.notes + ("This run is exploratory: it cannot promote a feature.",)

    payload: RunPayload = {
        "ok": True,
        "record_id": updated.id,
        "status": updated.status,
        "cohort": updated.cohort,
        "scored": scored_label(plan),
        "notes": list(notes),
    }
    if games_out is not None:
        payload["games_out"] = str(games_out)
    return payload, [_export_entry(record) for record in game_records]


def _all_records(repo_root: Path) -> list[ExperimentRecord]:
    """Return every record of the registry that loads, so the spend rule sees the whole set."""
    return [get_record(record_id, repo_root) for record_id in list_records(repo_root)]


def _check_one(record_id: str, repo_root: Path) -> CheckEntry:
    """Validate one record, then check its status, immutability, and result."""
    record = get_record(record_id, repo_root)
    if record.id != record_id:
        raise HockeyModelError(
            f"the file is named {record_id!r} but the record id is {record.id!r}; "
            "rename the file or restore the id"
        )
    validate_kind(record)
    _check_look(record, repo_root)
    _check_features_known(record)
    _check_status_matches_result(record)
    problem = status_problem(record)
    if problem is not None:
        raise HockeyModelError(f"experiment {record.id!r}: {problem}")
    entry: CheckEntry = {"id": record.id, "status": record.status, "valid": True}

    commit = registration_commit(record.id, repo_root)
    if commit is None:
        entry["immutability"] = "not checked: git does not track the record"
    else:
        check_immutable_fields(record, commit, repo_root)
        check_one_shot(record, repo_root)
        check_withdrawn(record, repo_root)
        entry["registration_commit"] = commit

    if record.result is not None:
        entry["has_result"] = True
        _verify_result_hash(record, repo_root)

    return entry


def _check_features_known(record: ExperimentRecord) -> None:
    """Raise when the candidate features are not a usable feature list."""
    problem = feature_name_problem(record.candidate_features)
    if problem is not None:
        raise HockeyModelError(f"experiment {record.id!r}: candidate features: {problem}")


def _check_status_matches_result(record: ExperimentRecord) -> None:
    """Raise when the status and the result disagree.

    A registered or withdrawn record holds no result. A promoted or rejected record holds one.
    A confirmation record may be inconclusive with no result, because a run without an
    interval writes none. These rules hold for every cohort: a consumer record states its
    result beside ``promoted`` or ``rejected``, because the other repository answers yes or no
    about the forecast.
    """
    has_result = record.result is not None
    if record.status in {STATUS_REGISTERED, STATUS_WITHDRAWN} and has_result:
        raise HockeyModelError(
            f"experiment {record.id!r}: status is {record.status!r} but the record holds a result"
        )
    if record.status in {STATUS_PROMOTED, STATUS_REJECTED} and not has_result:
        raise HockeyModelError(
            f"experiment {record.id!r}: status is {record.status!r} but the record holds no result"
        )
    if record.cohort == CONSUMER and record.status == STATUS_INCONCLUSIVE:
        raise HockeyModelError(
            f"experiment {record.id!r}: status is 'inconclusive'; a consumer look answers yes or "
            "no about the forecast, so set the status to 'promoted' or 'rejected' and record the "
            "link to its report"
        )


def _verify_result_hash(record: ExperimentRecord, repo_root: Path) -> None:
    """Check that the per-game CSV named by the result still matches its recorded hash.

    The path is relative to the repository root and must stay inside the results directory.
    A consumer record has no CSV here, because the other repository writes its own report.
    """
    result = confirmation_result(record.result)
    if result is None:
        return
    path = (repo_root / result.csv_path).resolve()
    if not path.is_relative_to(results_dir(repo_root).resolve()):
        raise HockeyModelError(
            f"experiment {record.id!r}: the result path {result.csv_path!r} is not inside "
            f"{REGISTRY_DIR_NAME}/{RESULTS_DIR_NAME}/; use a path relative to the repository root"
        )
    if not path.is_file():
        raise HockeyModelError(
            f"experiment {record.id!r}: the result names {result.csv_path!r}, which is not "
            "in the repository; add the per-game CSV with the result"
        )
    if _file_hash(path) != result.csv_hash:
        raise HockeyModelError(
            f"experiment {record.id!r}: {result.csv_path!r} does not match the hash "
            f"{result.csv_hash!r} recorded with the result"
        )


def _check_confirmation_can_run(record: ExperimentRecord) -> None:
    """Check that a confirmation record may run."""
    if record.status != STATUS_REGISTERED:
        raise HockeyModelError(
            f"experiment {record.id!r}: confirmation status is {record.status!r}, "
            "expected registered"
        )
    if record.result is not None:
        raise HockeyModelError(
            f"experiment {record.id!r}: already has a result; "
            "a change requires a new record, not a re-run"
        )


def _check_look(record: ExperimentRecord, repo_root: Path) -> None:
    """Raise when the look number of a confirmation record breaks the registry rule."""
    number = record.id[:4]
    ids = list_records(repo_root)
    twins = [other for other in ids if other[:4] == number and other != record.id]
    if twins:
        raise HockeyModelError(
            f"experiment {record.id!r}: registry number {number} is also used by {twins[0]!r}; "
            "a new record needs a new number"
        )
    earlier = []
    for other in (i for i in ids if i[:4] < number):
        try:
            earlier.append(get_record(other, repo_root))
        except HockeyModelError as exc:
            raise HockeyModelError(
                f"experiment {record.id!r}: cannot count the earlier record {other!r} "
                f"for the look number: {exc}"
            ) from exc
    problem = look_problem(record, earlier)
    if problem is not None:
        raise HockeyModelError(f"experiment {record.id!r}: {problem}")


def record_with_result(
    record: ExperimentRecord, report: BacktestReport, csv_path: Path, repo_root: Path
) -> ExperimentRecord:
    """Return a copy of the record with the run's status and result written in.

    A run with no interval has no result to record. The run then fails before it
    saves, so the look is not spent on a run that scored nothing.
    """
    model = require_interval(record, report)
    data = record.to_dict()
    data["status"] = confirmation_status(record, report)
    data["result"] = {
        "games": model.games,
        "difference": model.mean_diff_vs_elo,
        "interval": list(interval_of(model)),
        "csv_path": csv_path.relative_to(repo_root).as_posix(),
        "csv_hash": _file_hash(csv_path),
    }
    return ExperimentRecord.from_dict(data)


def _export_entry(game: GameRecord) -> GameExport:
    """Turn one backtest game record into an export row."""
    return {
        "game_id": game.game_id,
        "start": iso_utc(game.start),
        "home": game.home,
        "away": game.away,
        "run": game.run,
        "home_win_prob": game.home_win_prob,
        "home_won": game.home_won,
    }


def _file_hash(path: Path) -> str:
    """Compute the SHA-256 hash of a file's contents."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise HockeyModelError(f"cannot read {path} to hash it: {exc}") from exc


def main() -> None:
    """CLI entry point for ``hockey-model experiments check``."""
    result = check_all()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
