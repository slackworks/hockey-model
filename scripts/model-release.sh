#!/usr/bin/env bash
# Read the assets of a model-reports-DATE release. Source this file; it only defines functions.
#
# Usage: source model-release.sh
#   model_asset_names TAG          Print each asset name of the release, one per line.
#   model_report_names DAY NAMES   Print the names of NAMES that are report files of DAY.
#   model_unlisted REPORTS INDEX   Print each report file of REPORTS that INDEX does not list.
#   model_download TAG NAME DIR    Download one asset into DIR, and refuse an empty one.
#   model_read_release TAG DAY DIR Read the assets of a release, and its index into DIR. Sets:
#                                    model_assets   every asset name
#                                    model_reports  the report files of DAY
#                                    model_orphans  the report files that the index does not list
#                                    model_index    the path of the index when it lists every
#                                                   report file, else empty
#
# The caller gives the release calls their token. Each function returns 1 on a failure, after
# a message on stderr.

model_asset_names() {
  gh release view "$1" --json assets --jq '.assets[].name' || {
    echo "model-release: cannot list the assets of release $1; gh's error is above" >&2
    return 1
  }
}

model_report_names() {
  local day="$1" names="$2" rc=0
  grep -E "^model-report-$day-[0-9]{6}Z\.json\$" <<<"$names" || rc=$?
  # grep exits 1 when no line matches, which is an answer here.
  if ((rc > 1)); then
    echo "model-release: cannot match the asset names of $day (grep exit $rc)" >&2
    return 1
  fi
}

model_unlisted() {
  local reports="$1" index="$2" listed name
  listed="$(jq -r '.builds[] | .file | if type == "string" then .
    else error("a build has no file name") end' "$index")" || {
    echo "model-release: cannot read the build names of $index; check the index" >&2
    return 1
  }
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    if ! grep -qxF -- "$name" <<<"$listed"; then
      printf '%s\n' "$name"
    fi
  done <<<"$reports"
}

model_download() {
  local tag="$1" name="$2" dir="$3"
  if ! gh release download "$tag" --pattern "$name" --dir "$dir" --clobber ||
    [[ ! -s "$dir/$name" ]]; then
    echo "model-release: cannot download $name from $tag, or it is empty. Run the workflow again." >&2
    return 1
  fi
}

# The four model_ variables are the result, and the sourcing script reads them.
# shellcheck disable=SC2034
model_read_release() {
  local tag="$1" day="$2" dir="$3"
  model_index=""
  model_assets="$(model_asset_names "$tag")" || return 1
  model_reports="$(model_report_names "$day" "$model_assets")" || return 1
  model_orphans="$model_reports"
  if grep -qxF "index-$day.json" <<<"$model_assets"; then
    model_download "$tag" "index-$day.json" "$dir" || return 1
    model_orphans="$(model_unlisted "$model_reports" "$dir/index-$day.json")" || return 1
    [[ -n "$model_orphans" ]] || model_index="$dir/index-$day.json"
  fi
}
