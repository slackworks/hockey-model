"""The NHL steps of a backfill: one year at a time, newest year first."""

from collections.abc import Iterator
from datetime import date, timedelta

from hockey_model.game_day import game_day_of
from hockey_model.store.nhl_writes import games_missing_boxscore
from hockey_model.store.refresh_context import RefreshRun
from hockey_model.store.refresh_nhl import (
    BACKLOG_BEFORE,
    SCHEDULE_DAYS_AHEAD,
    note_unresolved,
    plan_unresolved,
    read_boxscores,
    read_days,
    score_days,
    score_gaps,
)
from hockey_model.store.refresh_old_work import old_work_left
from hockey_model.store.refresh_revisit import revisit_boxscores
from hockey_model.types import HockeyModelError

# A backfill reads this many game days at a time. A refresh that spends its time budget
# leaves the older windows for the next run.
WINDOW_DAYS = 365


def windows(first: date, last: date) -> Iterator[tuple[date, date]]:
    """Yield ``(start, end)`` game-day windows from ``last`` back to ``first``, newest first.

    Both ends are included, and the windows do not overlap.
    """
    end = last
    while end >= first:
        start = max(first, end - timedelta(days=WINDOW_DAYS - 1))
        yield start, end
        end = start - timedelta(days=1)


def _budget_stall_error() -> HockeyModelError:
    """Return the error for a run that the time budget stopped before it reached the backlog.

    Every later run with the same budget reads the same open days and the days that closed
    since the last run, and it stops at the same place. The backfill never finishes. The error
    makes the run exit 1 instead of 75.
    """
    return HockeyModelError(
        "refresh: the backfill spent its time budget before it finished one day or game, "
        "or before it read an older one, so it cannot make progress; "
        "give --budget-seconds a larger value "
        "(BACKFILL_BUDGET_S in scripts/daily-prepare.sh)"
    )


def _recent_games(run: RefreshRun, start: date, end: date, cutoff: date) -> list[int]:
    """Return the ids of games in the window from ``cutoff`` on that lack a boxscore.

    Such a game is an arrival of the last days, so reading it is not a step through the backlog.
    """
    if end < cutoff:
        return []
    return games_missing_boxscore(run.conn, max(start, cutoff), end)


def nhl(run: RefreshRun) -> None:
    """Read the score days and the boxscores. A backfill reads them window by window."""
    if run.backfill_from is None:
        score_days(run)
        waiting = games_missing_boxscore(run.conn)
        with run.step("boxscores", "missing", len(waiting)):
            read_boxscores(run, waiting)
        revisit_boxscores(run)
        return
    last_day = game_day_of(run.now) + timedelta(days=SCHEDULE_DAYS_AHEAD)
    if run.backfill_from > last_day:
        raise HockeyModelError(
            f"refresh: --backfill-from {run.backfill_from} is after {last_day}, the last day "
            "that the schedule reads; give an earlier date"
        )
    gaps = score_gaps(run)
    unresolved, due = plan_unresolved(run)
    cutoff = game_day_of(run.now) - BACKLOG_BEFORE
    complete = True
    stopped_by_budget = False
    progress = 0
    finished = 0
    for start, end in windows(run.backfill_from, last_day):
        days = {start + timedelta(days=n) for n in range((end - start).days + 1)}
        window_due = [day for day in due if start <= day <= end]
        worklist = sorted(days | set(window_due))
        with run.step("score-days", f"{start}..{end}", len(worklist)):
            days_read = read_days(run, worklist, gaps, window_due, cutoff)
        missing = games_missing_boxscore(run.conn, start, end)
        with run.step("boxscores", f"{start}..{end}", len(missing)):
            boxes = read_boxscores(
                run, missing, _recent_games(run, start, end, cutoff), settled=True
            )
        complete = complete and days_read.clean and boxes.clean
        progress += days_read.progress + boxes.progress
        finished += days_read.finished + boxes.finished
        if days_read.stopped or boxes.stopped:
            run.notes.append(f"backfill: stopped in the window {start} to {end}")
            # The first read that stopped the window gives the reason, so a boxscore read that
            # finds the clock spent after a failed day read does not take the blame.
            stopped_by_budget = days_read.timed_out if days_read.stopped else boxes.timed_out
            break
    if not complete:
        run.notes.append("backfill: some days or games are unread; run it again")
    if progress == 0 and stopped_by_budget:
        # A run that finished a recent day moves the next run on. A run that finished
        # nothing, or that leaves old work behind, repeats itself with the same budget.
        if finished == 0 or old_work_left(run, run.backfill_from, cutoff, gaps):
            run.errors.append(_budget_stall_error())
    note_unresolved(run, unresolved)
    run.backfill_complete = complete
