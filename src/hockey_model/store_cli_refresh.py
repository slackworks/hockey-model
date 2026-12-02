"""The refresh command of the store CLI.

The TLA+ model of the daily prepare covers the exit code that this command returns, so the
model shards name this module and not the whole store CLI (specs/shards.json).
"""

import argparse
import os
from datetime import UTC, datetime, timedelta

from hockey_model.sources.http import HttpClient
from hockey_model.store.db import connect, db_path_from_env
from hockey_model.store.refresh import RefreshReport, refresh, refresh_starters
from hockey_model.types import HockeyModelError


def _report_json(report: RefreshReport) -> dict[str, object]:
    return {
        "written": report.written,
        "errors": [{"type": type(e).__name__, "message": str(e)} for e in report.errors],
        "notes": list(report.notes),
        "credits": list(report.credits),
        "backfill_complete": report.backfill_complete,
        "timed_out": report.timed_out,
        "events_timed_out": report.events_timed_out,
        "events_unread": dict(report.events_unread),
        "events_year": report.events_year,
        "pending": report.pending,
    }


def _budget_seconds(args: argparse.Namespace) -> timedelta | None:
    """Return the seconds that a run may spend, and refuse a value that cannot mean a budget.

    ``--budget-seconds`` stops a backfill, and it needs ``--backfill-from``: a plain refresh that
    stopped before its last source would exit 0 and report nothing. ``--events-budget-seconds``
    is the budget of the event backlog, and it is separate (#392).
    """
    if args.starters_only and args.budget_seconds is not None:
        raise HockeyModelError("refresh: --starters-only has no budget; drop --budget-seconds")
    if args.starters_only and args.events_budget_seconds is not None:
        raise HockeyModelError(
            "refresh: --starters-only reads no event backlog; drop --events-budget-seconds"
        )
    if args.budget_seconds is not None and args.backfill_from is None:
        raise HockeyModelError(
            "refresh: --budget-seconds needs --backfill-from; a plain refresh that stops early "
            "would exit 0 and report nothing. A plain refresh bounds its event backlog with "
            "--events-budget-seconds"
        )
    if args.events_budget_seconds is not None and args.backfill_from is not None:
        raise HockeyModelError(
            "refresh: --backfill-from reads the whole event backlog; drop "
            "--events-budget-seconds, and bound the backfill with --budget-seconds"
        )
    for flag, value in (
        ("--budget-seconds", args.budget_seconds),
        ("--events-budget-seconds", args.events_budget_seconds),
    ):
        if value is not None and value <= 0:
            raise HockeyModelError(f"refresh: {flag} is {value}; give a number above 0")
    return None if args.budget_seconds is None else timedelta(seconds=args.budget_seconds)


def refresh_command(args: argparse.Namespace) -> tuple[object, int]:
    if args.starters_only and args.backfill_from is not None:
        raise HockeyModelError("refresh: a backfill reads every source; drop --starters-only")
    budget = _budget_seconds(args)
    events_budget = (
        None
        if args.events_budget_seconds is None
        else timedelta(seconds=args.events_budget_seconds)
    )
    conn = connect(db_path_from_env(os.environ))
    try:
        if args.starters_only:
            report = refresh_starters(
                conn,
                HttpClient(),
                now=datetime.now(UTC),
                clock=lambda: datetime.now(UTC),
                retry_skipped=args.retry_skipped,
            )
        else:
            report = refresh(
                conn,
                HttpClient(),
                now=datetime.now(UTC),
                backfill_from=args.backfill_from,
                clock=lambda: datetime.now(UTC),
                reread_moneypuck=args.reread_moneypuck,
                retry_skipped=args.retry_skipped,
                retry_failed=args.retry_failed,
                budget=budget,
                events_budget=events_budget,
            )
    finally:
        conn.close()
    return _report_json(report), 1 if report.errors else 0
