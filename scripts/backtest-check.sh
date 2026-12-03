#!/usr/bin/env bash
# Run `hockey-model backtest-check` and keep its answer apart from its failure (#290).
# Source this file; it only defines names.
#
# Usage: source backtest-check.sh; check_backtest_files REPORT_JSON GAMES_CSV
#   Returns 0 when the files match the contract. Returns BACKTEST_MISMATCH when they do not,
#   so a rebuild can fix them. Any other code means the check did not run, and a rebuild
#   cannot fix that. BACKTEST_ERROR holds the error text. The command never sees GH_TOKEN.

# The value of BACKTEST_MISMATCH_EXIT in src/hockey_model/backtest_contract.py.
# shellcheck disable=SC2034  # the caller reads it
BACKTEST_MISMATCH=3

check_backtest_files() {
  # shellcheck disable=SC2034  # the caller reads it
  BACKTEST_ERROR="$(env -u GH_TOKEN uv run hockey-model backtest-check \
    --report "$1" --games "$2" 2>&1 >/dev/null)"
}
