"""The model report commands: build the report, and the steps of its publish (#453)."""

import argparse
import json
import os
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

from hockey_model.game_day import game_day_of
from hockey_model.game_model.nhl_model import NhlGameModel
from hockey_model.model_report import build_model_report, write_model_report
from hockey_model.model_report_index import rebuild_index
from hockey_model.model_report_publish import prepare_publish
from hockey_model.report_gate import decide_model_report
from hockey_model.store.db import connect, db_path_from_env
from hockey_model.store.fits import LIVE_LABEL, FitRef, load_fit
from hockey_model.types import HockeyModelError


def _model_report(args: argparse.Namespace) -> tuple[object, int]:
    now = datetime.now(UTC)
    day = args.date if args.date is not None else game_day_of(now)
    conn = connect(db_path_from_env(os.environ))
    try:
        model = NhlGameModel(conn, load_fit(conn, FitRef(label=LIVE_LABEL)))
        # Actions sets GITHUB_SHA. A local run has no commit to name.
        code = os.environ.get("GITHUB_SHA")
        report = build_model_report(model, day, now=now, code_sha=code, level=args.level)
    finally:
        conn.close()
    path = write_model_report(report, args.out_dir)
    return {"date": day.isoformat(), "games": len(report["games"]), "file": str(path)}, 0


def _decide(args: argparse.Namespace) -> tuple[object, int]:
    published = None if args.published == "unknown" else args.published == "true"
    decision = decide_model_report(
        ahead=args.ahead == "true",
        dry_run=args.dry_run,
        games=args.games,
        published=published,
        complete=args.complete == "true",
    )
    return asdict(decision), 0


def _prepare(args: argparse.Namespace) -> tuple[object, int]:
    return prepare_publish(args.report, args.index, args.out_dir, rebuilt=args.rebuilt), 0


def _reindex(args: argparse.Namespace) -> tuple[object, int]:
    if not args.files_dir.is_dir():
        raise HockeyModelError(
            f"model-report-reindex: {args.files_dir} is not a directory; pass the directory "
            "that holds the downloaded report files"
        )
    files = sorted(args.files_dir.glob(f"model-report-{args.date.isoformat()}-*.json"))
    index = rebuild_index(args.date, files)
    if index is None:
        return {"date": args.date.isoformat(), "builds": 0, "out": None}, 0
    args.out.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"date": args.date.isoformat(), "builds": len(index["builds"]), "out": str(args.out)}, 0


MODEL_REPORT_HANDLERS = {
    "model-report": _model_report,
    "model-report-decide": _decide,
    "model-report-prepare": _prepare,
    "model-report-reindex": _reindex,
}


def _add_build(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="Eastern game day to predict; default is the game day that holds now",
    )
    parser.add_argument("--out-dir", type=Path, required=True, metavar="DIR")
    parser.add_argument("--level", type=float, default=0.8)


def _add_decide(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--games", type=int, required=True)
    parser.add_argument(
        "--ahead",
        choices=("true", "false"),
        required=True,
        help="whether the last puck drop of the day is still to come",
    )
    parser.add_argument(
        "--published",
        choices=("true", "false", "unknown"),
        default="unknown",
        help="whether the day has a release. With unknown, check lookup_needed in the answer:"
        " when it is true, read the release and ask again",
    )
    parser.add_argument(
        "--complete",
        choices=("true", "false"),
        default="true",
        help="whether the release holds an index that lists every report file",
    )
    parser.add_argument("--dry-run", action="store_true")


def _add_prepare(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--report", type=Path, required=True, metavar="PATH")
    parser.add_argument(
        "--index",
        type=Path,
        default=None,
        metavar="PATH",
        help="the index of the release; leave it out when the day has no release",
    )
    parser.add_argument(
        "--rebuilt",
        action="store_true",
        help="the index was rebuilt from the report files, so the write job uploads it",
    )
    parser.add_argument("--out-dir", type=Path, required=True, metavar="DIR")


def _add_reindex(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--date", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--files-dir", type=Path, required=True, metavar="DIR")
    parser.add_argument("--out", type=Path, required=True, metavar="PATH")


def add_model_report_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """Add the parsers of the model report commands."""
    _add_build(
        add_parser(
            "model-report",
            help="write the model report of one Eastern game day, as one JSON file",
        )
    )
    _add_decide(
        add_parser(
            "model-report-decide",
            help="decide the model report publish of a trigger from the facts the gate read",
        )
    )
    _add_prepare(
        add_parser(
            "model-report-prepare",
            help="check a model report and write the files that its publish uploads",
        )
    )
    _add_reindex(
        add_parser(
            "model-report-reindex",
            help="rebuild the index of a model report day from its report files",
        )
    )
