#!/usr/bin/env bash
# Print the NHL game ids of one publish run, one for each line (#391).
#
# Usage: pbp-games.sh --input TEXT [--help]
#   --input  The game ids of a publish run, separated by spaces or commas.
#
# stdout: one ten-digit game id for each line, in the order that the input names them.
# stderr: the reason for a refused input.
# Exit codes: 0 for a list, 2 for an empty list or an id of another shape.
#
# The workflow runs this once, and both the reconcile step and the publish step read its output,
# so the games that a run reconciles are the games that it publishes.
set -euo pipefail

# shellcheck source=scripts/usage.sh
source "$(dirname "$0")/usage.sh"

input=""
seen=0

while (($# > 0)); do
  case "$1" in
  --input)
    if (($# < 2)); then
      echo "pbp-games: --input needs the game ids; see --help" >&2
      exit 2
    fi
    input="$2"
    seen=1
    shift 2
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    echo "pbp-games: unknown argument '$1'; see --help" >&2
    exit 2
    ;;
  esac
done

if ((seen == 0)); then
  echo "pbp-games: --input is required; see --help" >&2
  exit 2
fi

# Shape only: the store names a game that does not exist, and the reconcile step reports it.
read -ra games <<<"${input//,/ }"
if ((${#games[@]} == 0)); then
  echo "pbp-games: the input names no game; pass one ten-digit NHL game id, or several" \
    "separated by spaces or commas. The ids are the game_id of the store." >&2
  exit 2
fi

for game in "${games[@]}"; do
  if [[ ! "$game" =~ ^[0-9]{10}$ ]]; then
    echo "pbp-games: '$game' is not a ten-digit NHL game id; the ids are the game_id of the" \
      "store, such as 2025020709." >&2
    exit 2
  fi
  echo "$game"
done
