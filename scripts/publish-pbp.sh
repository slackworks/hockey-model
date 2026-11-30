#!/usr/bin/env bash
# Publish one game read of the play-by-play dataset to the release tagged pbp-SEASON (#332).
#
# Usage: publish-pbp.sh --db PATH --season SEASON --game GAME_ID --assets DIR [--help]
#   --db      The store file that the export reads.
#   --season  The season of the release, such as 20252026. The index refuses a game of another
#             season, so a wrong value stops the run before any upload.
#   --game    The NHL game id of the game to publish.
#   --assets  A directory for the exported files and the index. The script creates it.
#
# The script exports both assets of one game, adds the game to the index of the season, and
# uploads only the files that the release does not already hold. An asset is named by its game
# and its two observation ids, so a later reconciliation of the same game writes a new asset
# and leaves every earlier asset in place. Read docs/design/pbp-shift-publish.md.
#
# The index download and the index upload are a read-modify-write of one asset, so run one
# publish at a time per season, in a concurrency group such as hockey-model-pbp-SEASON.
#
# Only the release calls need GH_TOKEN. The script reads it once, unsets it, and gives it to
# each release call alone, so the package commands never see the write token.
#
# stdout: nothing. stderr: one line for each action and for each failure.
# Exit codes: 0 after the release holds the assets and an index that names them, 1 for a
# failed check or release call, 2 for a bad argument.
set -euo pipefail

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

if [[ -z "$db" || -z "$season" || -z "$game" || -z "$assets" ]]; then
  echo "publish-pbp: --db, --season, --game, and --assets are required; see --help" >&2
  exit 2
fi
# Shape only: the commands read the values again, and they name the fix for a bad one.
if [[ ! "$season" =~ ^[0-9]{8}$ ]]; then
  echo "publish-pbp: --season '$season' is not a season such as 20252026" >&2
  exit 2
fi
if [[ ! "$game" =~ ^[0-9]{10}$ ]]; then
  echo "publish-pbp: --game '$game' is not a ten-digit NHL game id" >&2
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
# The count of the names in a list. An empty list holds no name.
list_lines() {
  local names="$1"
  if [[ -z "$names" ]]; then
    echo 0
    return 0
  fi
  grep -c '' <<<"$names"
}

# Both commands check each asset against its schema, so a refused asset stops the run here.
if ! exported="$(uv run hockey-model pbp-export --db "$db" --game "$game" \
  --out-dir "$assets")"; then
  echo "publish-pbp: the export of game $game failed; its error is above. Nothing was uploaded. Run store reconcile for the game, then this command again." >&2
  exit 1
fi
events_file="$(jq -er '.files[0] | select(type == "string")' <<<"$exported")" ||
  {
    echo "publish-pbp: the export of game $game printed no file; it printed: $exported. Nothing was uploaded." >&2
    exit 1
  }
shifts_file="$(jq -er '.files[1] | select(type == "string")' <<<"$exported")" ||
  {
    echo "publish-pbp: the export of game $game printed no shift file; it printed: $exported. Nothing was uploaded." >&2
    exit 1
  }

# The pair of observation ids is the identity of one read, and it names both assets.
pbp_obs="$(jq -er '.pbp_obs | select(type == "number")' "$events_file")" ||
  {
    echo "publish-pbp: $events_file names no play-by-play observation. Nothing was uploaded." >&2
    exit 1
  }
shift_obs="$(jq -er '.shift_obs | select(type == "number")' "$events_file")" ||
  {
    echo "publish-pbp: $events_file names no shift observation. Nothing was uploaded." >&2
    exit 1
  }

# The index is a read-modify-write of one asset, so an existing one is downloaded first and the
# command adds this game's entry to it. A release that holds no index gets one of this game.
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

# Every asset of one read goes up before the index that names it, so an entry in the index is
# proof that both assets are on the release. A retry after a finished publish ends here, and it
# finds the new index equal to the old one. A reconcile of a listed pair makes a new index that
# carries the new status, so that run goes on and uploads the index alone (#332 review).
index="$assets/$index_name"
# The release holds orphan assets that the index does not list, so the cap check counts the
# assets of the release and not the entries of the index. The count of the release already holds
# its index, so this run adds one only when the release has no index to replace, and it adds a
# data asset only when the release lacks that name. A run that only replaces a listed entry adds
# no asset at all.
release_assets=0
if [[ -n "$existing_assets" ]]; then
  release_assets="$(list_lines "$existing_assets")"
fi
uploads=0
if ! list_has "${existing_assets:-}" "$index_name"; then
  uploads=$((uploads + 1))
fi
if ! list_has "${existing_assets:-}" "$(basename "$events_file")"; then
  uploads=$((uploads + 1))
fi
if ! list_has "${existing_assets:-}" "$(basename "$shifts_file")"; then
  uploads=$((uploads + 1))
fi
index_args=(--db "$db" --season "$season" --events "$events_file" --shifts "$shifts_file"
  --out "$index" --release-assets "$release_assets" --release-uploads "$uploads")
if [[ -n "$existing" ]]; then
  index_args+=(--existing "$existing")
fi
if ! indexed="$(uv run hockey-model pbp-index "${index_args[@]}")"; then
  echo "publish-pbp: the index refused the assets, this season, or the release cap; its error is above. Nothing was uploaded." >&2
  exit 1
fi
if ! games="$(jq -er '.games | select(type == "number")' <<<"$indexed")"; then
  echo "publish-pbp: pbp-index printed no game count; it printed: $indexed. Nothing was uploaded." >&2
  exit 1
fi

# The index of an earlier game was the base of this one, so a run that wrote the same games and
# the same withheld list has nothing to do: every asset of this read is up and listed. That is
# the retry of a finished publish. Only the check time of the index differs then.
if [[ -n "$existing" ]] && jq -e --slurp \
  '(.[0].games == .[1].games) and (.[0].withheld == .[1].withheld)' "$index" "$existing" \
  >/dev/null 2>&1; then
  echo "publish-pbp: $tag already lists game $game, read $pbp_obs-$shift_obs. Nothing was uploaded." >&2
  exit 0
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
events_state="$(status_of "$events_file" "$(basename "$events_file")" "$check_dir")" || exit 1
shifts_state="$(status_of "$shifts_file" "$(basename "$shifts_file")" "$check_dir")" || exit 1

if [[ "$answer" == "missing" ]]; then
  files=()
  if [[ "$events_state" == "new" ]]; then files+=("$events_file"); fi
  if [[ "$shifts_state" == "new" ]]; then files+=("$shifts_file"); fi
  files+=("$index")
  # The draft is cleaned on the create's own failure, because the message of release_write
  # cannot say that a draft holds the tag.
  if ! GH_TOKEN="$read_token" gh release create "$tag" "${files[@]}" \
    --title "NHL play-by-play and shifts $season" \
    --notes "Play-by-play and shift data of the $season NHL season. Read $index_name for every asset, its game date, and its sha256. docs/design/pbp-shift-publish.md describes the assets."; then
    echo "publish-pbp: the creation of the release failed on $tag; gh's error is above." >&2
    clean_draft
    echo "publish-pbp: the create may have left a draft of $tag, and it is removed above when it did. Run this command again." >&2
    exit 1
  fi
  echo "publish-pbp: created the release $tag with game $game and $games listed game(s)." >&2
  exit 0
fi

for file_and_state in "$events_file:$events_state" "$shifts_file:$shifts_state"; do
  file="${file_and_state%:*}"
  state="${file_and_state##*:}"
  if [[ "$state" == "new" ]]; then
    release_write "the upload of $(basename "$file")" release upload "$tag" "$file"
  fi
done
release_write "the upload of $index_name" release upload "$tag" "$index" --clobber
echo "publish-pbp: $tag holds game $game and $games listed game(s)." >&2
