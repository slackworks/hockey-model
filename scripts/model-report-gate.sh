#!/usr/bin/env bash
# Decide whether this scheduled trigger publishes the model report.
#
# Usage: model-report-gate.sh [--date YYYY-MM-DD] [--force] [--dry-run]
#                             [--margin-seconds N] [--prep-ends ISO] [--help]
#   --date   Eastern game day to check. Default: the game day that holds now.
#   --force  Build even when a daily-prepare run holds the store group past the last game.
#   --margin-seconds  Seconds the build needs after a prepare run ends. Default: 0.
#   --prep-ends ISO
#            End of the window of the daily-prepare job that holds the store group now, or
#            empty when no run holds it, as prep-running.sh prints it.
#   --dry-run  Build a model report that the caller does not publish.
#
# Reads GH_TOKEN for the release lookup.
#
# Prints one JSON object on stdout, in the shape that report-gate.sh prints:
#   {"due": bool, "publish": bool, "tag": str, "reason": str, "date": str}.
# The model report stays due until the last puck drop of the day, not the first (#453).
# "reason" is one of:
#   due           the day has no model report release and a game is still ahead
#   replace       the day has a release and a game is still ahead; a changed build adds to it
#   late          every game started and the day has no release; the first report publishes
#   all-started   every game started and the day has a release
#   no-games      the schedule lists no games and the day has no release
#   dry-run       the report is built and not published
#   prepare-wait  a prepare run holds the store group and can run past the last puck drop
#   manual-wait   a manual prepare run waits or runs, and this run would only add to a
#                 published day, so it stands aside (#295)
# Exits non-zero when the schedule payload is malformed, a lookup fails, the decision step
# fails, or the day has no game inside its window while the feed lists a game outside it.
set -euo pipefail

# Only the release and run lookups need the token, so the export goes away here (#313).
read_token="${GH_TOKEN:-}"
unset GH_TOKEN REPORT_GH_TOKEN

day=""
have_date=false
force=false
dry_run=false
prep_ends=""
margin_s=0

# shellcheck source=scripts/usage.sh
source "$(dirname "$0")/usage.sh"

while (($# > 0)); do
  case "$1" in
  --date)
    if (($# < 2)); then
      echo "model-report-gate: --date needs a value YYYY-MM-DD; see --help" >&2
      exit 2
    fi
    day="$2"
    have_date=true
    shift 2
    ;;
  --margin-seconds)
    if (($# < 2)) || [[ ! "$2" =~ ^[0-9]+$ ]]; then
      echo "model-report-gate: --margin-seconds needs whole seconds; see --help" >&2
      exit 2
    fi
    margin_s="$2"
    shift 2
    ;;
  --prep-ends)
    if (($# < 2)); then
      echo "model-report-gate: --prep-ends needs an ISO instant; see --help" >&2
      exit 2
    fi
    prep_ends="$2"
    shift 2
    ;;
  --force)
    force=true
    shift
    ;;
  --dry-run)
    dry_run=true
    shift
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "model-report-gate: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

# shellcheck source=scripts/valid-day.sh
source "$(dirname "$0")/valid-day.sh"
# shellcheck source=scripts/release-exists.sh
source "$(dirname "$0")/release-exists.sh"
# shellcheck source=scripts/model-release.sh
source "$(dirname "$0")/model-release.sh"
if [[ "$have_date" == true ]] && ! is_valid_day "$day"; then
  echo "model-report-gate: --date '$day' is not a real date YYYY-MM-DD; see --help" >&2
  exit 2
fi

args=(--margin-seconds "$margin_s" --prep-ends "$prep_ends")
if [[ "$have_date" == true ]]; then
  args+=(--date "$day")
fi
status_json="$(uv run hockey-model report-due "${args[@]}")" || {
  echo "model-report-gate: report-due failed; its error is above" >&2
  exit 1
}
required='(.date | type == "string") and (.games | type == "number")'
required+=' and (.games_outside_window | type == "number")'
required+=' and (.last_puck_drop_passed | type == "boolean")'
required+=' and (.prep_blocks_model_report | type == "boolean")'
if ! jq -e "$required" <<<"$status_json" >/dev/null; then
  echo "model-report-gate: report-due payload lacks date, games, games_outside_window," \
    "last_puck_drop_passed, or prep_blocks_model_report: $status_json" >&2
  exit 1
fi
day="$(jq -r '.date' <<<"$status_json")"
games="$(jq -r '.games' <<<"$status_json")"
outside="$(jq -r '.games_outside_window' <<<"$status_json")"
# A feed that lists the day under the wrong date drops every game, and the gate must not
# read that as an off day.
if [[ "$games" == "0" && "$outside" != "0" ]]; then
  echo "model-report-gate: $day has no game inside its window, and the feed lists $outside" \
    "game(s) outside it. The feed date is probably wrong; check report-due's stderr." >&2
  exit 1
fi
ahead="$(jq -r 'if .last_puck_drop_passed then "false" else "true" end' <<<"$status_json")"
tag="model-reports-$day"

# The decision is in report_gate.py. $1 says whether the day has a release, and $2 whether the
# release holds an index that lists every report file.
decided() {
  local out flags=()
  [[ "$dry_run" == true ]] && flags=(--dry-run)
  if ! out="$(uv run hockey-model model-report-decide --games "$games" --ahead "$ahead" \
    --published "$1" --complete "${2:-true}" ${flags[@]+"${flags[@]}"})"; then
    echo "model-report-gate: model-report-decide failed; its error is above" >&2
    return 1
  fi
  local fields='(.due | type == "boolean") and (.publish | type == "boolean")'
  fields+=' and (.reason | type == "string") and (.lookup_needed | type == "boolean")'
  if ! jq -e "$fields" <<<"$out" >/dev/null 2>&1; then
    echo "model-report-gate: model-report-decide payload lacks due, publish, reason, or" \
      "lookup_needed: $out" >&2
    return 1
  fi
  printf '%s' "$out"
}

# Print a decision that skips this run, with the reason $1.
stand_aside() {
  jq -nc --arg tag "$tag" --arg date "$day" --arg reason "$1" \
    '{due: false, publish: false, tag: $tag, reason: $reason, date: $date}'
}

decision="$(decided unknown)" || exit 1
if [[ "$(jq -r '.lookup_needed' <<<"$decision")" == "true" ]]; then
  answer="$(GH_TOKEN="$read_token" release_status "$tag")"
  case "$answer" in
  published) published=true ;;
  missing) published=false ;;
  *)
    echo "model-report-gate: the release lookup for $tag failed: ${answer#failed: }" >&2
    exit 1
    ;;
  esac
  decision="$(decided "$published")" || exit 1
  # After the last puck drop no build runs, so a release that lacks its index is repaired by a
  # run of its own. The check reads the assets only when nothing else makes the run due.
  if [[ "$published" == true && "$(jq -r '.reason' <<<"$decision")" == "all-started" ]]; then
    check_dir="$(mktemp -d)"
    if ! GH_TOKEN="$read_token" model_read_release "$tag" "$day" "$check_dir"; then
      rm -rf "$check_dir"
      echo "model-report-gate: cannot read the assets of $tag; its error is above" >&2
      exit 1
    fi
    rm -rf "$check_dir"
    if [[ -z "$model_index" ]]; then
      echo "::warning::model-report-gate: $tag has no index that lists every report file, and" \
        "every game started. This run repairs the index." >&2
      decision="$(decided true false)" || exit 1
    fi
  fi
fi

due="$(jq -r '.due' <<<"$decision")"
blocks="$(jq -r '.prep_blocks_model_report' <<<"$status_json")"
if [[ "$due" == "true" && "$blocks" == "true" && "$force" != true && "$dry_run" != true ]]; then
  echo "::warning::model-report-gate: a daily-prepare run holds the hockey-model-store group," \
    "and its window ends at or after the last puck drop of $day. This run would wait behind" \
    "it, so it builds no model report." >&2
  stand_aside prepare-wait
  exit 0
fi

if [[ "$(jq -r '.reason' <<<"$decision")" == "replace" ]]; then
  pending="$(GH_TOKEN="$read_token" bash "$(dirname "$0")/manual-prepare-pending.sh")" || {
    echo "model-report-gate: the manual prepare lookup failed; its error is above" >&2
    exit 1
  }
  if [[ "$pending" == "yes" ]]; then
    echo "::warning::model-report-gate: a manual daily-prepare run waits or runs, and $day" \
      "already has a model report release. The build would take the one waiting slot of the" \
      "hockey-model-store group, so this run stands aside (#295)." >&2
    stand_aside manual-wait
    exit 0
  fi
fi

jq -c --arg tag "$tag" --arg date "$day" '{due, publish, tag: $tag, reason, date: $date}' \
  <<<"$decision"
