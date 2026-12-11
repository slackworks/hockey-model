#!/usr/bin/env bash
# Build the model report of one game day, and write the files that its publish uploads.
#
# Usage: build-model-report.sh --date YYYY-MM-DD --out-dir DIR [--publish]
#                              [--refreshed-marker PATH] [--help]
#   --date     Eastern game day to predict.
#   --out-dir  Directory for the files of the publish. Created when missing.
#   --publish  Compare the build with the model-reports-DATE release of the day. Without it,
#              the script reads no release, and its files stand for a dry run.
#   --refreshed-marker PATH
#              A file that says an earlier step of this job upgraded the store and read the
#              starters. When it exists, the build reads the store as it is, so both reports
#              of the job give the same numbers.
#
# Reads the store path from HOCKEY_MODEL_DB. With --publish, reads REPORT_GH_TOKEN once, then
# unsets it, so only the release calls carry it. The token needs to read releases only.
#
# Writes to --out-dir, when the build adds something to the release:
#   model-report-DATE-HHMMSSZ.json and entry.json, its index entry;
#   index-rebuilt.json, when the release held a report file that its index did not list;
#   SHA256SUMS, the sums that publish-model-report.sh checks;
#   complete, the marker that is written last. With no marker, nothing publishes.
#
# While the first puck drop is ahead, a day with no prepared-DATE marker skips with exit code
# 0, because the next hourly prepare can still make it. After that it exits 1. A failed step
# stops the script. Exit 2 for a bad argument or a missing setting.
set -euo pipefail

day=""
out_dir=""
publish=false
refreshed_marker=""
read_token="${REPORT_GH_TOKEN:-}"
unset REPORT_GH_TOKEN GH_TOKEN

here="$(dirname "$0")"
# shellcheck source=scripts/usage.sh
source "$here/usage.sh"

while (($# > 0)); do
  case "$1" in
  --date)
    if (($# < 2)); then
      echo "build-model-report: --date needs a value YYYY-MM-DD; see --help" >&2
      exit 2
    fi
    day="$2"
    shift 2
    ;;
  --out-dir)
    if (($# < 2)); then
      echo "build-model-report: --out-dir needs a directory; see --help" >&2
      exit 2
    fi
    out_dir="$2"
    shift 2
    ;;
  --refreshed-marker)
    if (($# < 2)); then
      echo "build-model-report: --refreshed-marker needs a path; see --help" >&2
      exit 2
    fi
    refreshed_marker="$2"
    shift 2
    ;;
  --publish)
    publish=true
    shift
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "build-model-report: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

if [[ -z "$day" || -z "$out_dir" ]]; then
  echo "build-model-report: --date and --out-dir are required; see --help" >&2
  exit 2
fi
# shellcheck source=scripts/valid-day.sh
source "$here/valid-day.sh"
# shellcheck source=scripts/release-exists.sh
source "$here/release-exists.sh"
# shellcheck source=scripts/model-release.sh
source "$here/model-release.sh"
# shellcheck source=scripts/run-step.sh
source "$here/run-step.sh"
RUN_STEP_COMMAND=build-model-report
if ! is_valid_day "$day"; then
  echo "build-model-report: --date '$day' is not a real date YYYY-MM-DD; see --help" >&2
  exit 2
fi
if [[ -z "${HOCKEY_MODEL_DB:-}" ]]; then
  echo "build-model-report: HOCKEY_MODEL_DB must name the store file; see --help" >&2
  exit 2
fi
# An empty token makes gh fall back to the stored login, so a local run would read as a person.
if [[ "$publish" == true && -z "$read_token" ]]; then
  echo "build-model-report: REPORT_GH_TOKEN is empty. --publish reads the release with it." >&2
  exit 2
fi

store_dir="$(dirname "$HOCKEY_MODEL_DB")"
mkdir -p "$out_dir"
# A file of an earlier run in this directory must not stand for this run.
rm -f "$out_dir/complete" "$out_dir/SHA256SUMS" "$out_dir/entry.json" \
  "$out_dir/index-rebuilt.json" "$out_dir/model-report-$day-"*.json

if [[ ! -f "$store_dir/prepared-$day" ]]; then
  if ! due_json="$(uv run hockey-model report-due --date "$day")"; then
    echo "build-model-report: report-due failed while checking the puck drop; its error is above" >&2
    exit 1
  fi
  # A string "false" must not skip, so the fields have to have their JSON types.
  if ! jq -e '(.puck_drop_passed | type == "boolean") and (.games | type == "number")
    and (.games_outside_window | type == "number")' <<<"$due_json" >/dev/null; then
    echo "build-model-report: report-due payload lacks a boolean puck_drop_passed, games, or" \
      "games_outside_window: $due_json" >&2
    exit 1
  fi
  # A feed that lists the day under the wrong date drops every game, and a skip would hide that.
  outside="$(jq -r '.games_outside_window' <<<"$due_json")"
  if [[ "$outside" != "0" && "$(jq -r '.games' <<<"$due_json")" == "0" ]]; then
    echo "build-model-report: $day has no game inside its window, and the feed lists $outside" \
      "game(s) outside it. The feed date is probably wrong; check report-due's stderr for" \
      "the game ids." >&2
    exit 1
  fi
  if [[ "$(jq -r '.puck_drop_passed' <<<"$due_json")" == "false" ]]; then
    notice="build-model-report: no preparation for $day yet, and the first puck drop is still"
    notice+=" ahead. This run skips; the next hourly prepare can still finish it."
    echo "::notice::$notice" >&2
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      echo "$notice" >>"$GITHUB_STEP_SUMMARY"
    fi
    exit 0
  fi
  echo "build-model-report: no preparation for $day in $store_dir. Run the daily-prepare" \
    "workflow with date $day, then run this again." >&2
  exit 1
fi

if [[ -z "$refreshed_marker" || ! -f "$refreshed_marker" ]]; then
  run_step upgrade uv run hockey-model store upgrade
  run_step refresh uv run hockey-model refresh --starters-only
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
run_step build uv run hockey-model model-report --date "$day" --out-dir "$work/built" \
  >"$work/built.json"
if ! report="$(jq -er '.file | select(type == "string")' "$work/built.json")"; then
  echo "build-model-report: model-report printed no file name: $(cat "$work/built.json")" >&2
  exit 1
fi

# Set prepare_args to the index of the release. A release that holds a report file that its
# index does not list gets the index rebuilt from its files, so no started game is revised.
prepare_args=()
read_release() {
  local tag="model-reports-$day" answer name rebuilt
  # The token reaches only the release calls of this function.
  local -x GH_TOKEN="$read_token"
  answer="$(release_status "$tag")"
  case "$answer" in
  published) ;;
  missing) return 0 ;;
  *)
    echo "build-model-report: the release lookup for $tag failed: ${answer#failed: }" >&2
    return 1
    ;;
  esac
  model_read_release "$tag" "$day" "$work" || return 1
  if [[ -n "$model_index" ]]; then
    prepare_args=(--index "$model_index")
    return 0
  fi
  [[ -n "$model_reports" ]] || return 0
  echo "::warning::build-model-report: the index of $tag does not list every report file." \
    "It is rebuilt from the files." >&2
  mkdir -p "$work/files"
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    model_download "$tag" "$name" "$work/files" || return 1
  done <<<"$model_reports"
  # A package command needs no token.
  rebuilt="$(env -u GH_TOKEN uv run hockey-model model-report-reindex --date "$day" \
    --files-dir "$work/files" --out "$work/rebuilt.json")" || return 1
  if [[ "$(jq -r '.builds' <<<"$rebuilt")" != "0" ]]; then
    prepare_args=(--index "$work/rebuilt.json" --rebuilt)
  fi
}
if [[ "$publish" == true ]]; then
  # Not inside a condition, so set -e still applies to each command of the function.
  read_release
fi

run_step prepare uv run hockey-model model-report-prepare --report "$report" \
  --out-dir "$out_dir" ${prepare_args[@]+"${prepare_args[@]}"} >"$work/prepared.json"
if ! jq -e '(.publish | type == "boolean") and (.reason | type == "string")' \
  "$work/prepared.json" >/dev/null 2>&1; then
  echo "build-model-report: model-report-prepare printed no boolean publish and string reason:" \
    "$(cat "$work/prepared.json")" >&2
  exit 1
fi
publishes="$(jq -r '.publish' "$work/prepared.json")"
reason="$(jq -r '.reason' "$work/prepared.json")"
games="$(jq -r '.games // 0' "$work/prepared.json")"
left_out="$(jq -r '.left_out // 0' "$work/prepared.json")"
# A build that publishes must have written its sums, or the report would be lost.
if [[ "$publishes" == "true" && ! -f "$out_dir/SHA256SUMS" ]]; then
  echo "build-model-report: model-report-prepare says the build publishes ($reason), but it" \
    "wrote no SHA256SUMS to $out_dir" >&2
  exit 1
fi
if [[ ! -f "$out_dir/SHA256SUMS" ]]; then
  notice="build-model-report: the model report of $day is unchanged since the newest"
  notice+=" published build. Nothing publishes."
  echo "::notice::$notice" >&2
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    echo "$notice" >>"$GITHUB_STEP_SUMMARY"
  fi
  exit 0
fi
touch "$out_dir/complete"
echo "build-model-report: wrote the files of $day ($reason, $games game(s), $left_out left out)" >&2
