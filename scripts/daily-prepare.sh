#!/usr/bin/env bash
# Prepare one game day: refresh every source, run the backtest, and fit the model on the
# features that the backtest kept.
#
# Usage: daily-prepare.sh [--date YYYY-MM-DD] [--force] [--check-only] [--help]
#   --date   Eastern game day to prepare. Default: today in Eastern time.
#   --force  Rebuild the backtest and the fit for a day that is already prepared.
#            Without it, a day with a prepared-DATE marker and backtest files that pass
#            backtest-check skips both steps and exits 0 after the refresh. Files that fail
#            the check are built again, and a check that does not run stops the script.
#            --force also deletes the season row cache beside the store, so every season is
#            built again.
#   --check-only
#            Refresh and report whether the day needs a rebuild, then stop. Exit code 0 means
#            the day is prepared and nothing else is needed. Exit code 4 means the caller must
#            run this script again without --check-only. The check takes minutes, so the
#            workflow puts it in a short job that the report gate measures (#311). A store with
#            no finished backfill exits 4 at once, because the backfill needs the long window.
#
# Reads the store path from HOCKEY_MODEL_DB. The first backfill runs until a marker file
# next to the store says it finished. The backfill reads one year at a time, newest year
# first, and stops after BACKFILL_BUDGET_S seconds (default 1800). A stopped backfill
# writes no marker and exits with code 75. It resumes on the next run, because refresh
# skips what it already read. A budget that stops the backfill before it finishes one
# day or game exits with code 1, and so does a stop that reads no older day or game while
# older days wait. The message names --budget-seconds: raise BACKFILL_BUDGET_S. A run
# after the marker reads a slice of the event backlog, newest first, inside its own budget
# (EVENTS_BUDGET_S, default 120), so the count of unread events falls without a backfill
# run. BACKFILL_BUDGET_S must be above 0, because refresh refuses a budget of 0 and this
# script always passes the flag. Only EVENTS_BUDGET_S=0 turns its slice off, and it does so
# by leaving the flag off. The log names the year that the slice reads. The backtest files
# and a prepared-DATE marker go next to the store, where daily-report.sh finds them. The
# backtest and the fit build their feature rows one season at a time in up to
# BACKTEST_WORKERS processes (default 4, the cores of a GitHub runner), and the output does
# not change with the count. Any failed step stops the script with its exit code, so a
# failed run writes no marker.
set -euo pipefail

day=""
force=0
check_only=0
# A --check-only run stops at 4 when the day needs a rebuild. The exit code is a contract with
# daily-prepare.yml, so it sits in one place.
REBUILD_NEEDED=4

# shellcheck source=scripts/usage.sh
source "$(dirname "$0")/usage.sh"

while (($# > 0)); do
  case "$1" in
  --date)
    if (($# < 2)); then
      echo "daily-prepare: --date needs a value YYYY-MM-DD; see --help" >&2
      exit 2
    fi
    day="$2"
    shift 2
    ;;
  --force)
    force=1
    shift
    ;;
  --check-only)
    check_only=1
    shift
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "daily-prepare: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

# The day names files next to the store, so only a real date may pass.
# shellcheck source=scripts/valid-day.sh
source "$(dirname "$0")/valid-day.sh"
if [[ -n "$day" ]] && ! is_valid_day "$day"; then
  echo "daily-prepare: --date '$day' is not a real date YYYY-MM-DD; give an Eastern game day" >&2
  exit 2
fi
if [[ -z "${HOCKEY_MODEL_DB:-}" ]]; then
  echo "daily-prepare: HOCKEY_MODEL_DB must name the store file; see --help" >&2
  exit 2
fi
# The game day is the Eastern date, as GAME_TIME_ZONE in src/hockey_model/game_day.py says.
day="${day:-$(TZ=America/New_York date +%F)}"
store_dir="$(dirname "$HOCKEY_MODEL_DB")"
mkdir -p "$store_dir"

# shellcheck source=scripts/run-step.sh
source "$(dirname "$0")/run-step.sh"
# shellcheck source=scripts/backtest-check.sh
source "$(dirname "$0")/backtest-check.sh"
RUN_STEP_COMMAND=daily-prepare

# The cache restores a store that older code wrote. The upgrade keeps every row and writes a
# backup, so the run continues on the same store instead of stopping at the version check. A
# missing store file is skipped, because the first backfill below writes a current version.
run_step upgrade uv run hockey-model store upgrade --if-missing skip >&2

# The marker is written only after a backfill finishes. A store file without it is partial.
if ! command -v jq >/dev/null; then
  echo "daily-prepare: jq is not installed; it reads the refresh report and live_features" >&2
  exit 1
fi
marker="$HOCKEY_MODEL_DB.backfilled"
# A check-only run cannot run the backfill, because the backfill needs the long window. It
# reports the rebuild at once, and the long job then reads the store again.
if [[ "$check_only" == 1 && ! -f "$marker" ]]; then
  echo "daily-prepare: the store has no finished backfill; the rebuild needs the long job" >&2
  exit "$REBUILD_NEEDED"
fi
if [[ ! -f "$marker" ]]; then
  echo "daily-prepare: the store has no finished backfill; backfilling from 2014-10-01." >&2
  echo "daily-prepare: the backfill reads one year per window, newest first." >&2
  report="$store_dir/refresh-report.json"
  refresh_rc=0
  run_step refresh uv run hockey-model refresh --backfill-from 2014-10-01 \
    --budget-seconds "${BACKFILL_BUDGET_S:-1800}" >"$report" || refresh_rc=$?
  cat "$report"
  if ((refresh_rc != 0)); then
    exit "$refresh_rc"
  fi
  complete="$(jq -r '.backfill_complete' "$report")" || {
    echo "daily-prepare: cannot read $report with jq." >&2
    exit 1
  }
  case "$complete" in
  true) ;;
  false)
    echo "daily-prepare: the backfill stopped before it reached 2014-10-01; run it again." >&2
    exit 75
    ;;
  *)
    echo "daily-prepare: $report has no backfill_complete flag; the marker needs it" >&2
    exit 1
    ;;
  esac
  touch "$marker"
else
  # A plain refresh reads a slice of the event backlog by itself, newest first, so the backlog
  # falls without a backfill run (#392). The budget is small and separate, because the model
  # inputs come first and the event data waits for a report day. A budget of 0 leaves the flag
  # off, and the refresh then reads no backlog game.
  events_budget="${EVENTS_BUDGET_S:-120}"
  refresh_args=(refresh)
  if [[ "$events_budget" != 0 ]]; then
    refresh_args+=(--events-budget-seconds "$events_budget")
  fi
  run_step refresh uv run hockey-model "${refresh_args[@]}"
fi

# A day is complete when its marker exists and its backtest files pass the check that the
# publish step runs. The refresh above runs first, because it is cheap and keeps the store
# current for the report. The check runs before any file is replaced, so a skip leaves the
# files of the day in place.
backtest_json="$store_dir/backtest-$day.json"
backtest_games="$store_dir/backtest-games-$day.csv"
workers="${BACKTEST_WORKERS:-4}"
if [[ -f "$store_dir/prepared-$day" ]]; then
  why=""
  check_rc=0
  check_backtest_files "$backtest_json" "$backtest_games" || check_rc=$?
  case "$check_rc" in
  0) ;;
  "$BACKTEST_MISMATCH")
    why="backtest-check refused the files of the day: $BACKTEST_ERROR"
    ;;
  *)
    echo "daily-prepare: backtest-check did not run (exit code $check_rc):" \
      "$BACKTEST_ERROR" >&2
    echo "daily-prepare: a rebuild cannot fix this; fix that error, then run again." >&2
    exit 1
    ;;
  esac
  if [[ -z "$why" && "$force" == 0 ]]; then
    echo "daily-prepare: $day is already prepared (its backtest files pass backtest-check);" \
      "pass --force to rebuild" >&2
    exit 0
  fi
  if [[ -n "$why" ]]; then
    echo "daily-prepare: prepared-$day exists but $why; rebuilding" >&2
  fi
fi
# A day that reaches this line needs the backtest and the fit. A check-only run says so and
# stops before it removes any file, so the short job never rebuilds the store. The upgrade
# and the refresh above already ran, and the check-only run reports from the store they left.
if [[ "$check_only" == 1 ]]; then
  echo "daily-prepare: $day needs the backtest and the fit; the rebuild runs in the long job" >&2
  exit "$REBUILD_NEEDED"
fi

# Files of earlier days are stale. The release of each day already holds its own copy. A file of
# a later day stays, because a manual run for a past day must not remove the marker of today.
shopt -s nullglob
for stale in "$store_dir"/prepared-* "$store_dir"/backtest-*; do
  if [[ "${stale##*/}" =~ ([0-9]{4}-[0-9]{2}-[0-9]{2}) && "${BASH_REMATCH[1]}" < "$day" ]]; then
    rm -f "$stale"
  fi
done
shopt -u nullglob

# A forced rebuild reads no cached season, so a wrong cache file cannot survive a rebuild.
# SQLite resolves a link to the store file, and the cache sits beside the file it resolves to.
if [[ "$force" == 1 ]]; then
  store_file="$(realpath "$HOCKEY_MODEL_DB" 2>/dev/null || printf '%s' "$HOCKEY_MODEL_DB")"
  rm -rf "$(dirname "$store_file")/season-rows"
fi

# The backtest writes beside the final names. The final files and the marker change only after
# the fit succeeds, so a failed rebuild keeps the files of a day that was already prepared.
run_step backtest uv run hockey-model backtest --games-out "$backtest_games.new" \
  --workers "$workers" >"$backtest_json.new"
# A new file that fails the publish check stops here, before the fit and before it replaces
# the files of the day.
run_step check uv run hockey-model backtest-check --report "$backtest_json.new" \
  --games "$backtest_games.new" >/dev/null
# The fit serves only the features that passed the backtest's joint test. An empty list is
# the Elo alone, and the fit command takes it as an empty --features value.
live_features="$(jq -r '.live_features | join(",")' "$backtest_json.new")"
if [[ -z "$live_features" ]]; then
  echo "daily-prepare: no feature passed the joint test, so the fit is the Elo alone" >&2
fi
run_step fit uv run hockey-model fit --features "$live_features" --label live \
  --workers "$workers"
mv "$backtest_games.new" "$backtest_games"
mv "$backtest_json.new" "$backtest_json"
touch "$store_dir/prepared-$day"
