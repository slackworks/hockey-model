#!/usr/bin/env bash
# Publish one build of the model report to the model-reports-DATE release.
#
# Usage: publish-model-report.sh --date YYYY-MM-DD --report-dir DIR [--help]
#   --date        Eastern game day of the report.
#   --report-dir  Directory that build-model-report.sh wrote.
#
# This script holds the write token, so it runs no package code: only bash, jq, gh, and
# sha256sum. It reads GH_TOKEN once, unsets it, and gives it to the release calls only.
# Needs GITHUB_SHA, the commit that built the first report of the day.
#
# Steps:
#   1. Check each file against SHA256SUMS.
#   2. Read the index of the release. A release that holds a report file that its index does
#      not list stops the run, unless the build sent a rebuilt index that lists every file.
#   3. Remove each entry whose game started since the build, and each late entry of a game that
#      the release already holds. A file with no entry left is not published.
#   4. Publish only when a game is new or changed, a game that is ahead left the day, or the
#      header changed.
#   5. Upload the report file, then the index. A published report file is never replaced.
#
# Exit 0 when the release is current, also when nothing was uploaded. Exit 1 when a check or a
# release call fails. Exit 2 for a bad argument or a missing setting.
set -euo pipefail

read_token="${GH_TOKEN:-}"
unset GH_TOKEN

day=""
report_dir=""
here="$(dirname "$0")"
# shellcheck source=scripts/usage.sh
source "$here/usage.sh"

while (($# > 0)); do
  case "$1" in
  --date)
    if (($# < 2)); then
      echo "publish-model-report: --date needs a value YYYY-MM-DD; see --help" >&2
      exit 2
    fi
    day="$2"
    shift 2
    ;;
  --report-dir)
    if (($# < 2)); then
      echo "publish-model-report: --report-dir needs a directory; see --help" >&2
      exit 2
    fi
    report_dir="$2"
    shift 2
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "publish-model-report: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

if [[ -z "$day" || -z "$report_dir" ]]; then
  echo "publish-model-report: --date and --report-dir are required; see --help" >&2
  exit 2
fi
# shellcheck source=scripts/valid-day.sh
source "$here/valid-day.sh"
# shellcheck source=scripts/release-exists.sh
source "$here/release-exists.sh"
# shellcheck source=scripts/model-release.sh
source "$here/model-release.sh"
if ! is_valid_day "$day"; then
  echo "publish-model-report: --date '$day' is not a real date YYYY-MM-DD; see --help" >&2
  exit 2
fi
# An empty token makes gh fall back to the stored login, so a local run would publish as a person.
if [[ -z "$read_token" ]]; then
  echo "publish-model-report: GH_TOKEN is empty. Set it to the release token." >&2
  exit 2
fi
if [[ -z "${GITHUB_SHA:-}" ]]; then
  echo "publish-model-report: GITHUB_SHA must name the commit that built the report" >&2
  exit 2
fi

fail() {
  echo "publish-model-report: $* Nothing was published." >&2
  exit 1
}

# The index entry of a report file, made from the file, so an entry cannot contradict it.
# $1 is the file, $2 its SHA-256, and $3 its header_sha256, which jq cannot compute.
entry_of() {
  jq -c --arg sha "$2" --arg header "$3" '{
    file: ("model-report-" + .date + "-" + .generated_at[11:13] + .generated_at[14:16]
      + .generated_at[17:19] + "Z.json"),
    sha256: $sha,
    generated_at,
    schema_version,
    code_sha: .models.win.code_sha,
    header_sha256: $header,
    games: [.games[] | {game_id, content_sha256, as_of, made_after_start, start_utc}]
  }' "$1"
}

tag="model-reports-$day"
index_name="index-$day.json"
upload_dir="$report_dir/upload"
remote_dir="$report_dir/published-check"

[[ -f "$report_dir/complete" ]] || fail "$report_dir has no complete marker, so the build did not finish."
[[ -f "$report_dir/SHA256SUMS" ]] || fail "$report_dir has no SHA256SUMS file."
(cd "$report_dir" && sha256sum --check --strict --quiet SHA256SUMS >&2) ||
  fail "a file of $report_dir does not match its SHA-256."
summed="$(sed -n 's/^[0-9a-f]\{64\}  //p' "$report_dir/SHA256SUMS")"
# A file that the list does not name was never checked.
require_summed() {
  grep -qxF -- "$1" <<<"$summed" || fail "SHA256SUMS does not list $1."
}
rm -rf "$upload_dir" "$remote_dir"
mkdir -p "$upload_dir" "$remote_dir"

# The entry and the report. Both are absent when the build only repairs the index.
report=""
name=""
if [[ -f "$report_dir/entry.json" ]]; then
  require_summed entry.json
  name="$(jq -er '.file | select(type == "string")' "$report_dir/entry.json")" ||
    fail "entry.json names no file."
  [[ "$name" =~ ^model-report-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}Z\.json$ && "$name" == "model-report-$day-"* ]] ||
    fail "entry.json names '$name', which is not a model report file of $day."
  require_summed "$name"
  report="$report_dir/$name"
  jq -e --arg day "$day" '.date == $day and (.games | type == "array")' "$report" >/dev/null ||
    fail "$name is not a model report of $day."
  jq -e '(.games | length) > 0 or .score_day != null' "$report" >/dev/null ||
    fail "$name holds no game and no score_day read, so the games of the day may be missing."
  # The build job made entry.json, so the job takes only the header hash from it, and checks that
  # the rest equals what the report says.
  header="$(jq -er '.header_sha256 | select(type == "string" and test("^[0-9a-f]{64}\\z"))' \
    "$report_dir/entry.json")" || fail "entry.json has no header_sha256 of 64 hex digits."
  report_sha="$(sha256sum "$report" | cut -d ' ' -f 1)" || fail "cannot hash $name."
  derived="$(entry_of "$report" "$report_sha" "$header")" || fail "cannot read $name."
  jq -e --argjson derived "$derived" '. == $derived' "$report_dir/entry.json" >/dev/null ||
    fail "entry.json does not describe $name; it must hold exactly the file, hash, time, commit, and games of the report."
fi

# model-index-valid.jq holds the rules of model_report_index.schema.json. A file name of an index
# is a download pattern, so an index from the build job passes this check before a name reaches
# a download.
check_index() {
  local index="$1"
  jq -e --arg day "$day" '.date == $day' "$index" >/dev/null ||
    fail "$index is not an index of $day."
  jq -e -f "$here/model-index-valid.jq" "$index" >/dev/null ||
    fail "$index is not an index of $day that follows model_report_index.schema.json."
}

# The build job made the rebuilt index, so each entry is made again from the release file that it
# names. Only the header hash comes from the index, because jq cannot compute it.
verify_rebuilt() {
  local index="$1" files file sha header derived
  files="$(jq -r '.builds[].file' "$index")" || fail "cannot read the builds of $index."
  while IFS= read -r file; do
    [[ -n "$file" ]] || continue
    GH_TOKEN="$read_token" model_download "$tag" "$file" "$remote_dir" ||
      fail "the release read failed."
    sha="$(sha256sum "$remote_dir/$file" | cut -d ' ' -f 1)" || fail "cannot hash $file."
    header="$(jq -r --arg file "$file" '.builds[] | select(.file == $file) | .header_sha256' \
      "$index")" || fail "cannot read the header hash of $file in $index."
    derived="$(entry_of "$remote_dir/$file" "$sha" "$header")" || fail "cannot read $file."
    jq -e --arg file "$file" --argjson derived "$derived" \
      '.builds[] | select(.file == $file) | . == $derived' "$index" >/dev/null ||
      fail "the rebuilt index does not match the release file $file."
  done <<<"$files"
}

# Read the release: set answer, assets, current (the index to add to, or empty), and repair.
answer="$(GH_TOKEN="$read_token" release_status "$tag")"
case "$answer" in
published | missing) ;;
*) fail "the release lookup for $tag failed: ${answer#failed: }" ;;
esac
assets=""
current=""
repair=false
if [[ "$answer" == "published" ]]; then
  GH_TOKEN="$read_token" model_read_release "$tag" "$day" "$remote_dir" ||
    fail "the release read failed."
  assets="$model_assets"
  current="$model_index"
  unlisted="$model_orphans"
  if [[ -z "$current" && -f "$report_dir/index-rebuilt.json" ]]; then
    require_summed index-rebuilt.json
    unlisted="$(model_unlisted "$model_reports" "$report_dir/index-rebuilt.json")" ||
      fail "index-rebuilt.json cannot be read."
    if [[ -z "$unlisted" ]]; then
      check_index "$report_dir/index-rebuilt.json"
      verify_rebuilt "$report_dir/index-rebuilt.json"
      current="$report_dir/index-rebuilt.json"
      repair=true
    fi
  fi
  if [[ -z "$current" && -n "$unlisted" ]]; then
    fail "$tag holds report files that its index does not list: ${unlisted//$'\n'/ }. Run the workflow again; the build rebuilds the index."
  fi
fi
if [[ -n "$current" ]]; then
  check_index "$current"
fi

# A create that fails can leave a draft under the tag, and the tags lookup does not show a draft.
# The next run would then create the release again and fail. The run checked before the create
# that no release had the tag, so a draft with the tag now is the one that the create left.
clean_draft() {
  local drafts
  if ! drafts="$(GH_TOKEN="$read_token" gh release list --limit 1000 --json tagName,isDraft \
    --jq '.[] | select(.isDraft) | .tagName')"; then
    echo "publish-model-report: cannot list drafts; delete any draft of $tag by hand." >&2
    return 0
  fi
  if grep -qxF "$tag" <<<"$drafts"; then
    if GH_TOKEN="$read_token" gh release delete "$tag" --yes; then
      echo "publish-model-report: deleted the draft of $tag that the failed create left." >&2
    else
      echo "publish-model-report: cannot delete the draft of $tag; delete it by hand." >&2
    fi
  fi
}

# Run one release write with the token. A failure stops the script and names the step.
release_write() {
  local what="$1"
  shift
  if ! GH_TOKEN="$read_token" gh "$@"; then
    if [[ "$1 $2" == "release create" ]]; then
      clean_draft
    fi
    echo "publish-model-report: $what failed on $tag; gh's error is above. The release may be partly updated. Run the workflow again; the next build repairs the index." >&2
    exit 1
  fi
}

# Stop with exit code 0 and no new build. A rebuilt index is still uploaded.
skip() {
  if [[ "$repair" == true ]]; then
    cp "$current" "$upload_dir/$index_name"
    release_write "the upload of the rebuilt index" release upload "$tag" \
      "$upload_dir/$index_name" --clobber
    echo "publish-model-report: uploaded the rebuilt index of $tag." >&2
  fi
  echo "::notice::publish-model-report: $1 No new build was published." >&2
  exit 0
}

[[ -n "$report" ]] || skip "The build of $day adds nothing."

# A newer file answers every lookup first, so an older build adds nothing to the release.
if [[ -n "$current" ]]; then
  built_at="$(jq -r '.generated_at' "$report")" || fail "cannot read the time of $name."
  jq -e --arg at "$built_at" '(.builds | max_by(.generated_at) | .generated_at) > $at' \
    "$current" >/dev/null && skip "The release holds a newer build than $name."
fi

# The instants of a report have one fixed shape, so they compare as text. The build compared
# with its own clock (generated_at), and this job compares with the clock of the upload, because
# time has passed. The two answers agree when no game starts in between, and then the job's
# answer is the later and the right one.
now="$(date -u +%Y-%m-%dT%H:%M:%S.000000+00:00)"
published_ids='[]'
if [[ -n "$current" ]]; then
  published_ids="$(jq -c '[.builds[].games[].game_id] | unique' "$current")" ||
    fail "cannot read the games of the index of $tag."
fi
kept="$(jq -c --arg now "$now" --argjson published "$published_ids" '
  [.games[]
    | select(.made_after_start or .start_utc > $now)
    | select((.made_after_start and (.game_id | IN($published[]))) | not)
    | .game_id]' "$report")" || fail "cannot read the games of $name."
total="$(jq '.games | length' "$report")" || fail "cannot count the games of $name."
count="$(jq 'length' <<<"$kept")" || fail "cannot count the kept games of $name."
only_left=false
if ((count < total)); then
  echo "publish-model-report: $((total - count)) game(s) of $name started or are already published; they are left out." >&2
  if ((count == 0)); then
    # No entry is left, so the file says only that a game left the day, when one did. That needs
    # an index to compare with, and a read of the score day to be sure that the day is complete.
    [[ -n "$current" ]] || skip "Every game of $name started since the build."
    jq -e '.score_day != null' "$report" >/dev/null ||
      skip "Every game of $name started since the build, and the report has no score_day read."
    only_left=true
  fi
  jq -S --argjson kept "$kept" '.games |= map(select(.game_id | IN($kept[])))' "$report" \
    >"$upload_dir/$name" || fail "cannot write $name without the started games."
else
  cp "$report" "$upload_dir/$name"
fi
sha="$(sha256sum "$upload_dir/$name" | cut -d ' ' -f 1)" || fail "cannot hash $name."
entry="$(entry_of "$upload_dir/$name" "$sha" "$header")" || fail "cannot write the index entry of $name."

# Compare with the newest build once more: another run can publish after this build compared.
if [[ -n "$current" ]]; then
  # A game that the build lists but this run leaves out has not left the day, so $ids holds the
  # games of the whole build.
  built_ids="$(jq -c '[.games[].game_id]' "$report_dir/entry.json")" ||
    fail "cannot read the games of entry.json."
  changed="$(jq --argjson entry "$entry" --argjson ids "$built_ids" --arg now "$now" \
    --argjson only_left "$only_left" '
    (.builds | max_by(.generated_at)) as $newest
    | [$newest.games[] | [.game_id, .content_sha256]] as $pairs
    | any($newest.games[]; .start_utc > $now and (.game_id | IN($ids[]) | not))
      or (($only_left | not)
        and ($entry.header_sha256 != $newest.header_sha256
          or any($entry.games[]; [.game_id, .content_sha256] as $pair
            | ($pairs | any(. == $pair)) | not)))' \
    "$current")" || fail "cannot compare $name with the index of $tag."
  [[ "$changed" == "true" ]] || skip "$name holds the numbers of the newest build."
fi

# The index goes in as a file, not as an argument: Linux caps one argument at 128 KiB, and the
# index of a busy day can pass that. An empty input has no builds. The text is a jq program,
# so $day and $entry are jq variables.
# shellcheck disable=SC2016
merge='{
  schema_version: 1,
  date: $day,
  builds: ([.builds[]? | select(.file != $entry.file)] + [$entry] | sort_by(.generated_at, .file))
}'
if [[ -n "$current" ]]; then
  jq -S --arg day "$day" --argjson entry "$entry" "$merge" "$current" \
    >"$upload_dir/$index_name" || fail "cannot add $name to the index."
else
  jq -nS --arg day "$day" --argjson entry "$entry" "$merge" \
    >"$upload_dir/$index_name" || fail "cannot add $name to the index."
fi
jq -e -f "$here/model-index-valid.jq" "$upload_dir/$index_name" >/dev/null ||
  fail "the new index breaks the rules of model_report_index.schema.json."

# A name that the release holds with the same bytes is a retry. Other bytes stop the run.
on_release=false
if grep -qxF "$name" <<<"$assets"; then
  GH_TOKEN="$read_token" model_download "$tag" "$name" "$remote_dir" ||
    fail "cannot compare $name with the release."
  cmp -s "$upload_dir/$name" "$remote_dir/$name" ||
    fail "$name is already on $tag with other bytes; a published file is never replaced. Run the workflow again."
  on_release=true
fi

if [[ "$answer" == "missing" ]]; then
  notes="Every build of the model report of $day. $index_name lists them, oldest first. docs/design/model-report.md says how to read the one that was current at a given time."
  release_write "the creation of the release" release create "$tag" \
    "$upload_dir/$name" "$upload_dir/$index_name" \
    --target "$GITHUB_SHA" --title "NHL model reports $day" --notes "$notes" --latest=false
else
  if [[ "$on_release" == false ]]; then
    release_write "the upload of $name" release upload "$tag" "$upload_dir/$name"
  fi
  # The index is last, so it never names a file that is not there.
  release_write "the upload of $index_name" release upload "$tag" "$upload_dir/$index_name" --clobber
fi
echo "publish-model-report: published $name to $tag." >&2
