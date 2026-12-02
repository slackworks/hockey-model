"""Shared fixtures."""

import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from git_env import clear_git_env
from hypothesis import settings

from hockey_model import progress
from hockey_model.store.db import connect

# A loaded CI or dev machine makes a 200 ms wall-clock deadline fail a test at random.
# The tests check results, not speed.
settings.register_profile("default", deadline=None)
settings.load_profile("default")


def pytest_configure(config: pytest.Config) -> None:
    """Keep the git variables of a hook from reaching the git commands of a test."""
    clear_git_env()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """An empty store that closes after the test."""
    connection = connect(tmp_path / "store.db")
    yield connection
    connection.close()


class _ProgressLines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def progress_lines() -> Iterator[list[str]]:
    """Collect the progress lines that a test makes, as text, in the order they were logged."""
    handler = _ProgressLines()
    level = progress.LOGGER.level
    progress.LOGGER.addHandler(handler)
    progress.LOGGER.setLevel(logging.INFO)
    yield handler.lines
    progress.LOGGER.removeHandler(handler)
    progress.LOGGER.setLevel(level)


@pytest.fixture
def fakes(tmp_path: Path) -> Path:
    """Write fake `gh` and `uv` commands. Each records its arguments in calls.log.

    `gh api --include .../releases/tags/TAG` answers 200 for a tag in FAKE_RELEASES and 404
    otherwise, as the real command does. `gh release view TAG` answers the same way for the
    asset read. `gh release create` refuses a tag that already exists. FAKE_GH_FAIL makes
    every gh call fail with an auth error. FAKE_GH_WARN writes one line to stderr before a
    successful answer, as gh does for a deprecation. `gh api .../actions/runs?status=S`
    answers FAKE_RUNS_JSON_S when it is set and FAKE_RUNS_JSON otherwise, which defaults to no
    runs, and it fails when FAKE_RUNS_FAIL is set.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        'echo "gh $*" >> "$FAKE_CALLS"\n'
        'echo "gh GH_TOKEN=${GH_TOKEN-unset} REPORT_GH_TOKEN=${REPORT_GH_TOKEN-unset}"'
        ' >> "${FAKE_ENV_LOG:-/dev/null}"\n'
        'if [[ -n "${FAKE_GH_FAIL:-}" ]]; then echo "auth failed" >&2; exit 4; fi\n'
        'if [[ -n "${FAKE_GH_WARN:-}" ]]; then echo "$FAKE_GH_WARN" >&2; fi\n'
        # The mutation report reads the open issue list. The default is an empty list.
        'if [[ "$1 $2" == "issue list" ]]; then printf "%s\\n" "${FAKE_ISSUES:-[]}"; exit 0; fi\n'
        'if [[ "$1" == "api" ]]; then\n'
        '  path="${!#}"\n'
        # The workflow runs, which decide whether a prepare run holds the store group. The list
        # depends on the status, so FAKE_RUNS_JSON_<STATUS> answers one status and
        # FAKE_RUNS_JSON answers the rest. The default goes in its own variable, because a
        # brace in a ${...:-default} word makes bash end the expansion early.
        # The jobs of one run answer FAKE_JOBS_JSON, which defaults to no jobs. The lookup
        # reads the job start, because GitHub counts a job timeout from there.
        '  if [[ "$path" == */actions/runs/*/jobs* ]]; then\n'
        '    if [[ -n "${FAKE_JOBS_FAIL:-}" ]]; then echo "jobs boom" >&2; exit 1; fi\n'
        '    jobs_json="${FAKE_JOBS_JSON:-}"\n'
        '    if [[ -z "$jobs_json" ]]; then jobs_json=\'{"jobs":[]}\'; fi\n'
        '    printf "%s\\n" "$jobs_json"\n'
        "    exit 0\n"
        "  fi\n"
        '  if [[ "$path" == */actions/runs* ]]; then\n'
        '    if [[ -n "${FAKE_RUNS_FAIL:-}" ]]; then echo "runs boom" >&2; exit 1; fi\n'
        '    runs_json=""\n'
        "    for status in in_progress pending queued waiting requested; do\n"
        '      if [[ "$path" == *"status=$status"* ]]; then\n'
        '        var="FAKE_RUNS_JSON_${status^^}"\n'
        '        runs_json="${!var:-}"\n'
        "      fi\n"
        "    done\n"
        '    if [[ -z "$runs_json" ]]; then runs_json="${FAKE_RUNS_JSON:-}"; fi\n'
        '    if [[ -z "$runs_json" ]]; then runs_json=\'{"workflow_runs":[]}\'; fi\n'
        '    printf "%s\\n" "$runs_json"\n'
        "    exit 0\n"
        "  fi\n"
        # The ci runs of a commit answer FAKE_CI_RUNS. It defaults to a list with no run.
        '  if [[ "$path" == */actions/workflows/*/runs* ]]; then\n'
        '    if [[ -n "${FAKE_CI_RUNS_FAIL:-}" ]]; then echo "runs boom" >&2; exit 1; fi\n'
        '    runs_json="${FAKE_CI_RUNS:-}"\n'
        '    if [[ -z "$runs_json" ]]; then runs_json=\'{"workflow_runs":[]}\'; fi\n'
        '    printf "%s\\n" "$runs_json"\n'
        "    exit 0\n"
        "  fi\n"
        # The release lookup reads the repository first, so a token that cannot see the
        # repository is not read as a missing release.
        '  if [[ "$path" != */tags/* ]]; then\n'
        '    if [[ -n "${FAKE_NO_REPO:-}" ]]; then echo "HTTP/2.0 404 Not Found"; exit 1; fi\n'
        '    echo "HTTP/2.0 200 OK"\n'
        "    exit 0\n"
        "  fi\n"
        '  tag="${path##*/tags/}"\n'
        '  if grep -qxF "$tag" <<<"${FAKE_RELEASES:-}"; then echo "HTTP/2.0 200 OK"; exit 0; fi\n'
        '  echo "HTTP/2.0 404 Not Found"\n'
        "  exit 1\n"
        "fi\n"
        # FAKE_WRITE_FAIL names one release subcommand (upload, edit, or create) that fails.
        'if [[ -n "${FAKE_WRITE_FAIL:-}" && "$1 $2" == "release $FAKE_WRITE_FAIL" ]]; then\n'
        '  echo "write boom" >&2; exit 1\n'
        "fi\n"
        'tag="${3:-}"\n'
        'if [[ "$1 $2" == "release view" ]]; then\n'
        '  if grep -qxF "$tag" <<<"${FAKE_RELEASES:-}"; then\n'
        # The notes of a release answer FAKE_NOTES, and FAKE_NOTES_FAIL makes that read fail.
        '    if [[ "$*" == *"--json body"* ]]; then\n'
        '      if [[ -n "${FAKE_NOTES_FAIL:-}" ]]; then echo "notes boom" >&2; exit 1; fi\n'
        '      printf "%s\\n" "${FAKE_NOTES:-}"\n'
        '    elif [[ "$*" == *"--json"* ]]; then printf "%s\\n" "${FAKE_ASSETS:-}"; fi\n'
        "    exit 0\n"
        "  fi\n"
        '  echo "release not found" >&2\n'
        "  exit 1\n"
        "fi\n"
        # FAKE_DRAFT_AFTER_CREATE is the draft a failed create leaves: once a create call has run,
        # the list names it. FAKE_LIST_FAIL_AFTER_CREATE makes that list fail. FAKE_DELETE_FAIL
        # makes a delete fail. None of these change the answers before the create.
        'if [[ "$1 $2" == "release delete" && -n "${FAKE_DELETE_FAIL:-}" ]]; then\n'
        '  echo "delete boom" >&2; exit 1\n'
        "fi\n"
        'if [[ "$1 $2" == "release list" ]] && [[ -n "${FAKE_DRAFT_AFTER_CREATE:-}" ||'
        ' -n "${FAKE_LIST_FAIL_AFTER_CREATE:-}" ]]; then\n'
        '  if grep -q "^gh release create" "$FAKE_CALLS"; then\n'
        '    if [[ -n "${FAKE_LIST_FAIL_AFTER_CREATE:-}" ]]; then\n'
        '      echo "list boom" >&2; exit 1\n'
        "    fi\n"
        '    echo "${FAKE_DRAFT_AFTER_CREATE:-}"\n'
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        # FAKE_DRAFTS lists tag names, one per line, and each one is a draft. The --json form
        # answers the shape that gh prints: one object per release.
        'if [[ "$1 $2" == "release list" ]]; then\n'
        '  if [[ "$*" == *"--json"* ]]; then\n'
        '    printf "%s\\n" "${FAKE_DRAFTS:-}" | jq -R -s '
        "'split(\"\\n\") | map(select(length > 0) | {tagName: ., isDraft: true})'\n"
        "  else\n"
        '    printf "%s\\n" "${FAKE_DRAFTS:-}"\n'
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        'if [[ "$1 $2" == "release create" ]]; then\n'
        '  if grep -qxF "$3" <<<"${FAKE_RELEASES:-}"; then\n'
        '    echo "a release with the same tag name already exists" >&2\n'
        "    exit 1\n"
        "  fi\n"
        "fi\n"
        'if [[ "$1 $2" == "release download" ]]; then\n'
        '  if [[ -n "${FAKE_DOWNLOAD_FAIL:-}" ]]; then echo "download boom" >&2; exit 1; fi\n'
        '  if [[ -n "${FAKE_DOWNLOAD_EMPTY:-}" ]]; then exit 0; fi\n'
        '  pattern=""; dir=""\n'
        "  while (($# > 0)); do\n"
        '    case "$1" in --pattern) pattern="$2" ;; --dir) dir="$2" ;; esac\n'
        "    shift\n"
        "  done\n"
        # FAKE_ASSET_DOWNLOAD_FAIL and FAKE_ASSET_DOWNLOAD_EMPTY hold a branch of a name. A
        # download of a name that holds it fails, or writes nothing, and every other name reads.
        '  branch="${FAKE_ASSET_DOWNLOAD_FAIL:-}${FAKE_ASSET_DOWNLOAD_EMPTY:-}"\n'
        '  if [[ -n "$branch" && "$pattern" == *"$branch"* ]]; then\n'
        '    if [[ -n "${FAKE_ASSET_DOWNLOAD_FAIL:-}" ]]; then echo "boom" >&2; exit 1; fi\n'
        "    exit 0\n"
        "  fi\n"
        '  cp "$FAKE_REMOTE_DIR/$pattern" "$dir/$pattern"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    uv = bin_dir / "uv"
    uv.write_text(
        '#!/usr/bin/env bash\necho "uv $*" >> "$FAKE_CALLS"\n'
        'echo "uv GH_TOKEN=${GH_TOKEN-unset} REPORT_GH_TOKEN=${REPORT_GH_TOKEN-unset}"'
        ' >> "${FAKE_ENV_LOG:-/dev/null}"\n'
        # The mutation report runs the real helper, so its status is the real decision. The
        # path is absolute, because a bare name would find this fake again on PATH.
        'if [[ "$*" == "run python3 scripts/mutation_report.py"* ]]; then\n'
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model store upgrade"* ]]; then\n'
        '  if [[ -n "${FAKE_UPGRADE_FAIL:-}" ]]; then echo "upgrade boom" >&2; exit 2; fi\n'
        '  printf "{\\"changed\\": true, \\"to_version\\": 3}"; exit 0\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model refresh --backfill-from"* ]]; then\n'
        '  if [[ -n "${FAKE_REFRESH_FAIL:-}" ]]; then\n'
        '    printf "{\\"errors\\": [\\"boom\\"]}"; exit 1\n'
        "  fi\n"
        '  printf "{\\"backfill_complete\\": %s}" "${FAKE_BACKFILL_COMPLETE:-true}"\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model report-due"* ]]; then\n'
        '  if [[ -n "${FAKE_UV_FAIL:-}" ]]; then echo "uv boom" >&2; exit 3; fi\n'
        '  printf "%s" "$FAKE_DUE_JSON"\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model report-decide"* ]]; then\n'
        '  case "${FAKE_DECIDE_MODE:-}" in\n'
        '  fail) echo "decide boom" >&2; exit 3 ;;\n'
        "  empty) exit 0 ;;\n"
        '  partial) printf "{\\"due\\": true}"; exit 0 ;;\n'
        "  esac\n"
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        # The daily command writes the report JSON that a test names in FAKE_BUILT_REPORT.
        'if [[ "$*" == "run hockey-model daily "* && -n "${FAKE_BUILT_REPORT:-}" ]]; then\n'
        '  printf "%s\\n" "$FAKE_BUILT_REPORT" > "$7/report-$5.json"\n'
        "fi\n"
        # The compare step is the real command: it holds the comparison the script acts on.
        'if [[ "$*" == "run hockey-model report-compare"* ]]; then\n'
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        # The summary step is the real command: it holds the lines that open the release notes.
        'if [[ "$*" == "run hockey-model report-summary"* ]]; then\n'
        '  if [[ -n "${FAKE_SUMMARY_FAIL:-}" ]]; then echo "summary boom" >&2; exit 6; fi\n'
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        # The index step is the real command: it holds the schema check the publish script needs.
        'if [[ "$*" == "run hockey-model report-index"* ]]; then\n'
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        # The play-by-play steps are the real commands: they hold the schema checks and the
        # asset names that the release keeps (#332). FAKE_PBP_EXPORT answers the export or the
        # run with a payload of the test, so a test reaches the checks that read what the
        # command printed.
        'if [[ "$1 $2" == "run hockey-model" && "$3" == pbp-* ]]; then\n'
        '  case "$3" in pbp-export | pbp-publish)\n'
        '    if [[ -n "${FAKE_PBP_EXPORT:-}" ]]; then\n'
        '      printf "%s\\n" "$FAKE_PBP_EXPORT"\n'
        "      exit 0\n"
        "    fi\n"
        "    ;;\n"
        "  esac\n"
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        # The backtest check is the real command: it holds the contract the scripts need.
        'if [[ "$*" == "run hockey-model backtest-check"* ]]; then\n'
        '  if [[ -n "${FAKE_CHECK_FAIL:-}" ]]; then echo "check boom" >&2; exit 2; fi\n'
        '  exec "$FAKE_REAL_UV" "$@"\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model backtest --games-out "* ]]; then\n'
        '  if [[ -n "${FAKE_BACKTEST_FAIL:-}" ]]; then echo "backtest boom" >&2; exit 4; fi\n'
        '  echo "game_id,start,home,away,run,home_win_prob,home_won" > "$5"\n'
        '  printf "%s\\n" "$FAKE_BACKTEST_JSON"\n'
        "fi\n"
        'if [[ "$*" == "run hockey-model fit "* && -n "${FAKE_FIT_FAIL:-}" ]]; then\n'
        '  echo "fit boom" >&2; exit 5\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    for command in (gh, uv):
        command.chmod(0o755)
    return bin_dir
