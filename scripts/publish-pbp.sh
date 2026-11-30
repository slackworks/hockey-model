#!/usr/bin/env bash
# Publish game reads of the play-by-play dataset to the release tagged pbp-SEASON (#332, #393).
#
# Usage: publish-pbp.sh --db PATH --season SEASON
#          (--all-games | --games-file PATH | --game GAME_ID) --assets DIR [--help]
#   --db          The store file that the export reads.
#   --season      The season of the release, such as 20252026. The index refuses a game of
#                 another season, so a wrong value stops the run before any upload.
#   --all-games   Publish every game that the store holds for --season.
#   --games-file  Publish the games that this file names, one ten-digit game id per line. A
#                 blank line and a line that starts with # are skipped.
#   --game        Publish one game by its NHL game id.
#   --assets      A directory for the exported files and the index. The script creates it.
#
# The script exports the wanted games, adds each one to the index of the season, and uploads
# only the files that the release does not already hold. The index is written and uploaded once
# at the end of the run. An asset is named by its game and its two observation ids, so a later
# reconciliation of the same game writes a new asset and leaves every earlier asset in place.
# Read docs/design/pbp-shift-publish.md.
#
# A game that the store cannot publish is named, and it does not stop the run: every other game
# of the run still goes up, the index still names them, and the run exits 1.
#
# A log line waits in a buffer and prints in one write, because a single line that holds many
# game ids can pass PIPE_BUF and a concurrent write can split it. The buffer flushes on exit.
#
# The index download and the index upload are a read-modify-write of one asset, so run one
# publish at a time per season, in a concurrency group such as hockey-model-pbp-SEASON.
#
# Only the release calls need GH_TOKEN. The script reads it once, unsets it, and gives it to
# each release call alone, so the package commands never see the write token.
#
# stdout: the JSON of the pbp-publish run. stderr: one line for each action and for each failure.
# Exit codes: 0 after the release holds the assets and an index that names them, 1 for a failed
# check, a failed release call, or a game that the store cannot publish, 2 for a bad argument.
set -euo pipefail

# A log line is buffered and printed in one write, so a long list of names stays one line.
log_lines=()
flush_log() {
  if ((${#log_lines[@]} != 0)); then
    printf '%s\n' "${log_lines[@]}" >&2
    log_lines=()
  fi
}
trap flush_log EXIT

# The gh calls need the write token, and the package commands need no token at all. read_token
# holds the value, and the export goes away here, so no uv command sees the token. Each gh
# call gets it back with a prefix (#313).
read_token="${GH_TOKEN:-}"
unset GH_TOKEN
# An empty token makes gh fall back to the stored login, so a local run would publish as a person.
if [[ -z "$read_token" ]]; then
  echo "publish-pbp: GH_TOKEN is empty. Set it to the release token; without it gh uses the local login." >&2
  exit 2
fi

db=""
season=""
game=""
all_games=""
games_file=""
assets=""

# shellcheck source=scripts/usage.sh
source "$(dirname "$0")/usage.sh"
# shellcheck source=scripts/release-exists.sh
source "$(dirname "$0")/release-exists.sh"

while (($# > 0)); do
  case "$1" in
  --db)
    if (($# < 2)); then
      echo "publish-pbp: --db needs a file path; see --help" >&2
      exit 2
    fi
    db="$2"
    shift 2
    ;;
  --season)
    if (($# < 2)); then
      echo "publish-pbp: --season needs a season such as 20252026; see --help" >&2
      exit 2
    fi
    season="$2"
    shift 2
    ;;
  --game)
    if (($# < 2)); then
      echo "publish-pbp: --game needs a game id; see --help" >&2
      exit 2
    fi
    game="$2"
    shift 2
    ;;
  --all-games)
    all_games="1"
    shift
    ;;
  --games-file)
    if (($# < 2)); then
      echo "publish-pbp: --games-file needs a file path; see --help" >&2
      exit 2
    fi
    games_file="$2"
    shift 2
    ;;
  --assets)
    if (($# < 2)); then
      echo "publish-pbp: --assets needs a directory; see --help" >&2
      exit 2
    fi
    assets="$2"
    shift 2
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "publish-pbp: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

if [[ -z "$db" || -z "$season" || -z "$assets" ]]; then
  echo "publish-pbp: --db, --season, and --assets are required; see --help" >&2
  exit 2
fi
# One run reads the games one way, and each way names them once.
named=0
if [[ -n "$game" ]]; then named=$((named + 1)); fi
if [[ -n "$all_games" ]]; then named=$((named + 1)); fi
if [[ -n "$games_file" ]]; then named=$((named + 1)); fi
if ((named != 1)); then
  echo "publish-pbp: name the games one way with --all-games, --games-file, or --game; see --help" >&2
  exit 2
fi
# Shape only: the commands read the values again, and they name the fix for a bad one.
if [[ ! "$season" =~ ^[0-9]{8}$ ]]; then
  echo "publish-pbp: --season '$season' is not a season such as 20252026" >&2
  exit 2
fi
if [[ -n "$game" && ! "$game" =~ ^[0-9]{10}$ ]]; then
  echo "publish-pbp: --game '$game' is not a ten-digit NHL game id" >&2
  exit 2
fi
if [[ -n "$games_file" && ! -f "$games_file" ]]; then
  echo "publish-pbp: --games-file '$games_file' is not a file; write one game id per line" >&2
  exit 2
fi
if [[ ! -f "$db" ]]; then
  echo "publish-pbp: --db '$db' is not a file; read the games into the store first" >&2
  exit 2
fi

tag="pbp-$season"
index_name="index-pbp-$season.json"

# Stop after a failed write. gh's own message does not name the step, or say that the release
# may be partly updated (#348).
release_write() {
  local what="$1"
  shift
  if ! GH_TOKEN="$read_token" gh "$@"; then
    echo "publish-pbp: $what failed on $tag; gh's error is above. The release may be partly updated: run this command again, because every file that is up stays and a retry uploads only the rest." >&2
    exit 1
  fi
}

# A failed create can leave a draft under the tag (#350). GitHub answers 404 for the tag of a
# draft, so a retry would read the draft as a missing release and fail on a create that can
# never succeed. The tag was absent before the create, so a draft of it now is that draft.
clean_draft() {
  local drafts
  if ! drafts="$(GH_TOKEN="$read_token" gh release list --limit 100 --json tagName,isDraft \
    --jq '.[] | select(.isDraft) | .tagName')"; then
    echo "publish-pbp: cannot list the drafts; delete any draft of $tag by hand." >&2
    return 0
  fi
  if grep -qxF "$tag" <<<"$drafts"; then
    if GH_TOKEN="$read_token" gh release delete "$tag" --yes; then
      echo "publish-pbp: deleted the draft of $tag that the failed create left." >&2
    else
      echo "publish-pbp: cannot delete the draft of $tag; delete it by hand." >&2
    fi
  fi
}

mkdir -p "$assets"

# An asset list is one name per line. `grep -x` reads an empty line as a match, so an empty list
# would find every name present; these two read a list that holds nothing as a list of no names.
list_has() {
  local names="$1" name="$2"
  [[ -n "$names" ]] && grep -qxF "$name" <<<"$names"
}
list_has_matching() {
  local names="$1" pattern="$2"
  [[ -n "$names" ]] && grep -qE "$pattern" <<<"$names"
}

# The index is a read-modify-write of one asset, so an existing one is downloaded first and the
# command adds every game of this run to it. The download runs before the export, so a release
# that cannot be read stops the run before it writes any asset.
answer="$(GH_TOKEN="$read_token" release_status "$tag")"
case "$answer" in
published | missing) ;;
*)
  echo "publish-pbp: the release lookup for $tag failed: ${answer#failed: }." \
    "Nothing was uploaded." >&2
  exit 1
  ;;
esac
# release_status cannot see a draft, so a draft of the tag reads as missing. A create would
# then fail on the tag, so the run stops and names the two ways out (#350).
if [[ "$answer" == "missing" ]]; then
  if ! listed="$(GH_TOKEN="$read_token" gh release list --limit 100 --json tagName,isDraft)"; then
    echo "publish-pbp: cannot list the releases to check for a draft of $tag; gh's error is above. Nothing was uploaded." >&2
    exit 1
  fi
  if jq -e --arg tag "$tag" 'any(.[]; .tagName == $tag and .isDraft)' <<<"$listed" >/dev/null; then
    echo "publish-pbp: a draft release for $tag exists; publish it or delete it, then run this command again. Nothing was uploaded." >&2
    exit 1
  fi
fi

# A missing release holds no asset and no index, so both stay empty and the count stays zero.
existing=""
existing_assets=""
if [[ "$answer" == "published" ]]; then
  existing_assets="$(GH_TOKEN="$read_token" gh release view "$tag" --json assets \
    --jq '.assets[].name' | sort)" || {
    echo "publish-pbp: cannot list the assets of $tag; gh's error is above. Nothing was uploaded." >&2
    exit 1
  }
  # gh's --clobber deletes the old asset before it uploads the new one, so a failed index upload
  # leaves the release with no index. A new index then lists only the games of this run, and every
  # earlier entry is lost with no error (#332 review).
  if [[ -n "$existing_assets" ]] && ! list_has "$existing_assets" "$index_name" &&
    list_has_matching "$existing_assets" '^pbp-[0-9]{8}-'; then
    echo "publish-pbp: $tag holds play-by-play assets but no $index_name. A failed index upload" \
      "can drop it, and a new index would lose every earlier entry. Restore the index from its" \
      "source, or delete the assets by hand, then run this command again. Nothing was uploaded." >&2
    exit 1
  fi
  if [[ -n "$existing_assets" ]] && list_has "$existing_assets" "$index_name"; then
    check_dir="$assets/published-check"
    rm -rf "$check_dir"
    mkdir -p "$check_dir"
    if ! GH_TOKEN="$read_token" gh release download "$tag" --pattern "$index_name" \
      --dir "$check_dir" --clobber; then
      echo "publish-pbp: cannot download $index_name from $tag; gh's error is above. Nothing was uploaded." >&2
      exit 1
    fi
    if [[ ! -s "$check_dir/$index_name" ]]; then
      echo "publish-pbp: the download of $index_name from $tag is empty. Nothing was uploaded." >&2
      exit 1
    fi
    existing="$check_dir/$index_name"
  fi
fi

# One command exports every game of the run and writes the index once. It writes a file for each
# game that the store can publish, names every game that it cannot, and prints the files that it
# wrote, so the files of a failed game are never uploaded.
publish_args=(--db "$db" --season "$season" --out-dir "$assets" --out "$assets/$index_name")
if [[ -n "$game" ]]; then
  publish_args+=(--game "$game")
elif [[ -n "$all_games" ]]; then
  publish_args+=(--all-games)
else
  publish_args+=(--games-file "$games_file")
fi
if [[ -n "$existing" ]]; then
  publish_args+=(--existing "$existing")
fi
# The release holds orphan assets that the index does not list, so the cap check counts the
# assets of the release and not the entries of the index. A name that is on the release adds no
# slot, so the exact count needs the asset names of the release. The command counts both the
# release and the run from this one list.
if [[ -n "$existing_assets" ]]; then
  printf "%s\n" "$existing_assets" >"$assets/release-now.txt"
  publish_args+=(--release-list "$assets/release-now.txt")
fi

# A game that the store cannot publish exits 1 after the command writes the index of the games
# that it did publish, so the payload is read either way and the upload goes on. An exit 2 is a
# refusal, and a refusal prints no payload, so there is nothing to read and nothing to upload.
publish_code=0
if published="$(uv run hockey-model pbp-publish "${publish_args[@]}")"; then
  publish_code=0
else
  publish_code=$?
fi
if [[ "$publish_code" != "0" ]] && [[ -z "$published" ]]; then
  echo "publish-pbp: the run refused this command with exit $publish_code; its error is above. Nothing was uploaded to $tag." >&2
  exit 1
fi
if ! games="$(jq -er '.games | select(type == "number")' <<<"$published")"; then
  echo "publish-pbp: the run printed no game count; it printed: $published. Nothing was uploaded to $tag." >&2
  exit 1
fi
if ! season_of="$(jq -er '.season | select(type == "number")' <<<"$published")"; then
  echo "publish-pbp: the run printed no season; it printed: $published. Nothing was uploaded to $tag." >&2
  exit 1
fi
if [[ "$season_of" != "$season" ]]; then
  echo "publish-pbp: the run published season $season_of, not $season; its error is above. Nothing was uploaded to $tag." >&2
  exit 1
fi
# asset_name makes pbp-<digits>-<digits>-<digits>-<digits>.json, so a path holds no newline. The
# check reads the list before the join, because a joined path would split into two names when the
# loop reads one path per line.
if ! jq -e '.files | select(type == "array") | all(.[]; type == "string" and (contains("\n") | not))' \
  <<<"$published" >/dev/null; then
  echo "publish-pbp: the run printed no file list, or a path that holds a newline; it printed: $published. Nothing was uploaded to $tag." >&2
  exit 1
fi
export_files="$(jq -r '.files | if length == 0 then "" else join("\n") end' <<<"$published")"
if [[ -z "$export_files" ]]; then
  echo "publish-pbp: the run published no game, so it wrote no file; its error is above. Nothing was uploaded to $tag." >&2
  exit 1
fi
if ! published_games="$(jq -er '.published | select(type == "array") | join(",")' <<<"$published")"; then
  echo "publish-pbp: the run printed no published list; it printed: $published. Nothing was uploaded to $tag." >&2
  exit 1
fi
if ! published_count="$(jq -er '.published | length' <<<"$published")"; then
  echo "publish-pbp: the run printed no published list; it printed: $published. Nothing was uploaded to $tag." >&2
  exit 1
fi

# The run prints its payload on stdout, which this script captures, so the log names the games
# that went up and the games that did not. The run exits 1 when a game failed.
if ! failed_games="$(jq -r '.failed[] | "  game \(.game_id): \(.reason)"' <<<"$published")"; then
  echo "publish-pbp: the run printed a failure list that cannot be read; it printed: $published." >&2
  exit 1
fi
# The count of the index covers every earlier run, so the line names this run's count beside it.
log_lines+=("publish-pbp: published $published_count game(s) of this run: [$published_games];"
  "$tag now lists $games game(s).")
if [[ -n "$failed_games" ]]; then
  log_lines+=("publish-pbp: failed game(s):$failed_games")
fi
flush_log

index="$assets/$index_name"
# The index of an earlier game was the base of this one, so a run that wrote the same games and
# the same withheld list has nothing to do: every asset of this run is up and listed. That is
# the retry of a finished publish. Only the check time of the index differs then. A jq failure
# is not "the two differ": it means one of the files cannot be read, and the upload must not go on.
if [[ -z "$failed_games" ]] && [[ -n "$existing" ]]; then
  if same="$(jq -r --slurp \
    '(.[0].games == .[1].games) and (.[0].withheld == .[1].withheld)' "$index" "$existing")"; then
    if [[ "$same" == "true" ]]; then
      echo "publish-pbp: $tag already lists the games of this run. Nothing was uploaded." >&2
      printf "%s\n" "$published"
      exit "$publish_code"
    fi
  else
    echo "publish-pbp: cannot compare $index with $index_name on $tag; jq's error is above. Nothing was uploaded to $tag." >&2
    exit 1
  fi
fi

# A new name is uploaded. A name that the release holds with the same bytes is skipped. A name
# that it holds with other bytes stops the run, because a published asset is never replaced.
# The index is replaced, because it lists every asset of the release.
status_of() {
  local file="$1" name="$2" check_dir="$3"
  if ! list_has "${existing_assets:-}" "$name"; then
    echo new
    return 0
  fi
  if ! GH_TOKEN="$read_token" gh release download "$tag" --pattern "$name" \
    --dir "$check_dir" --clobber; then
    echo "publish-pbp: cannot download $name from $tag to compare it with this run; gh's error is above. Nothing was uploaded." >&2
    return 1
  fi
  if [[ ! -s "$check_dir/$name" ]]; then
    echo "publish-pbp: the download of $name from $tag is empty, so it cannot be compared with this run. Nothing was uploaded." >&2
    return 1
  fi
  if cmp -s "$file" "$check_dir/$name"; then
    echo "publish-pbp: $name is already on $tag with the same bytes; skipped." >&2
    echo same
    return 0
  fi
  echo "publish-pbp: $name is already on $tag with other bytes; a published asset is never replaced. Choose one: leave the asset as published, or delete it by hand on $tag and run the publish again." >&2
  return 1
}

check_dir="$assets/compare"
rm -rf "$check_dir"
mkdir -p "$check_dir"
# The names of the new files, one per line, and nothing when the release holds every file.
new_names=""
while IFS= read -r file; do
  if [[ -z "$file" ]]; then
    continue
  fi
  name="$(basename "$file")"
  state="$(status_of "$file" "$name" "$check_dir")" || exit 1
  if [[ "$state" == "new" ]]; then
    new_names+="$name"$'\n'
  fi
done <<<"$export_files"
new_names="${new_names%$'\n'}"

if [[ "$answer" == "missing" ]]; then
  # A missing release takes the whole run in one create, the index last, so one failed upload
  # leaves no release at all instead of a release with no index.
  create_files=()
  while IFS= read -r name; do
    if [[ -n "$name" ]]; then
      create_files+=("$assets/$name")
    fi
  done <<<"$new_names"
  create_files+=("$index")
  if ! GH_TOKEN="$read_token" gh release create "$tag" "${create_files[@]}" \
    --title "NHL play-by-play and shifts $season" \
    --notes "Play-by-play and shift data of the $season NHL season. Read $index_name for every asset, its game date, and its sha256. docs/design/pbp-shift-publish.md describes the assets."; then
    # The message of release_write cannot say that a draft holds the tag.
    echo "publish-pbp: the creation of the release failed on $tag; gh's error is above." >&2
    clean_draft
    echo "publish-pbp: the create may have left a draft of $tag, and it is removed above when it did. Run this command again." >&2
    exit 1
  fi
else
  while IFS= read -r name; do
    if [[ -z "$name" ]]; then
      continue
    fi
    release_write "the upload of $name" release upload "$tag" "$assets/$name"
  done <<<"$new_names"
  release_write "the upload of $index_name" release upload "$tag" "$index" --clobber
fi
echo "publish-pbp: $tag holds $games listed game(s) and the files of this run." >&2
printf "%s\n" "$published"
exit "$publish_code"
