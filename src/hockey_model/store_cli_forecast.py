"""The `forecast`, `replay`, and `artifacts` commands (#36)."""

import argparse
import os
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

from hockey_model.backtest.report_notes import MONEYPUCK_LEAK_NOTE
from hockey_model.forecast.export import ARCHIVED, MODES, ForecastRequest, export_forecast
from hockey_model.forecast.replay import read_forecast, replay_forecast
from hockey_model.forecast.status import artifact_status
from hockey_model.game_day import game_day_of
from hockey_model.store.db import connect, db_path_from_env
from hockey_model.store.fits import LIVE_LABEL, FitRef
from hockey_model.store.timestamps import parse_iso_utc
from hockey_model.types import HockeyModelError


def add_forecast_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """Add the parsers of the three commands."""
    forecast = add_parser(
        "forecast", help="write a frozen forecast of one game day, with the rows that it reads"
    )
    forecast.add_argument(
        "--date",
        type=date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="Eastern game day to predict; default is the game day that holds now",
    )
    forecast.add_argument("--out-dir", type=Path, required=True, metavar="DIR")
    forecast.add_argument(
        "--mode",
        choices=MODES,
        default=ARCHIVED,
        help="archived: a forecast as issued. strict: only the rows that the store held at"
        " --as-of. restatement: the rows of now, which is exploratory",
    )
    forecast.add_argument(
        "--as-of",
        default=None,
        metavar="ISO",
        help="past UTC time of a strict or a restatement forecast, such as"
        " 2026-11-05T17:00:00+00:00",
    )
    forecast.add_argument("--level", type=float, default=0.8)
    forecast.add_argument(
        "--fit-id",
        type=int,
        default=None,
        metavar="N",
        help="predict with saved fit N instead of the fit labelled live",
    )
    replay = add_parser(
        "replay", help="run a forecast file again from its snapshot; exit 1 when a value differs"
    )
    replay.add_argument("forecast", type=Path, metavar="PATH")
    artifacts = add_parser(
        "artifacts",
        help="say which saved fits need a rebuild, as JSON; exit 1 when a forecast"
        " file cannot be read",
    )
    artifacts.add_argument(
        "--forecast-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="the --out-dir of `forecast`; also say whether the live fit made each forecast",
    )


def _as_of(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return parse_iso_utc(text)
    except (ValueError, HockeyModelError) as exc:
        raise HockeyModelError(
            f"forecast: cannot read --as-of {text!r}: {exc}; "
            "pass a UTC time such as 2026-11-05T17:00:00+00:00"
        ) from exc


def forecast_command(args: argparse.Namespace) -> tuple[object, int]:
    """Export one forecast and name the file."""
    now = datetime.now(UTC)
    request = ForecastRequest(
        day=args.date if args.date is not None else game_day_of(now),
        mode=args.mode,
        as_of=_as_of(args.as_of),
        level=args.level,
        now=now,
        # Actions sets GITHUB_SHA. A local run has no commit to name.
        code_revision=os.environ.get("GITHUB_SHA") or None,
    )
    ref = FitRef(fit_id=args.fit_id) if args.fit_id is not None else FitRef(label=LIVE_LABEL)
    conn = connect(db_path_from_env(os.environ))
    try:
        path = export_forecast(conn, ref, request, args.out_dir)
    finally:
        conn.close()
    document = read_forecast(path)
    return {
        "file": str(path),
        "mode": document["mode"],
        "date": document["date"],
        "games": len(document["games"]),
        "left_out": len(document["left_out"]),
        "artifact_id": document["fit"]["artifact_id"],
    }, 0


def replay_command(args: argparse.Namespace) -> tuple[object, int]:
    """Replay one forecast file. A value that differs gives exit code 1."""
    result = replay_forecast(args.forecast)
    return asdict(result), 0 if result.match else 1


def artifacts_command(args: argparse.Namespace) -> tuple[object, int]:
    """Report the state of the saved fits and of the forecast files."""
    conn = connect(db_path_from_env(os.environ))
    try:
        status = artifact_status(conn, args.forecast_dir)
    finally:
        conn.close()
    # A file that cannot be read must not look like success to a caller.
    code = 1 if any(entry["error"] for entry in status["forecasts"]) else 0
    return {**status, "limitations": [MONEYPUCK_LEAK_NOTE]}, code
