"""Tests for publish-model-report.sh, the step that holds the write token (#453).

The handoff comes from the real prepare code, and a fake `gh` stands for the release.
"""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from model_publish_support import INDEX_NAME as _INDEX
from model_publish_support import handoff as _handoff
from model_publish_support import publish as _publish
from model_publish_support import release as _release
from model_publish_support import report_name as _name
from model_publish_support import uploaded as _uploaded
from model_publish_support import uploaded_index as _uploaded_index
from model_publish_support import writes as _writes
from model_report_support import (
    AHEAD,
    DAY,
    LATER,
    PAST,
    TAG,
    model_game,
    model_report,
)
from report_script_support import SHA, _calls, _env, _run

from hockey_model.model_report import check_model_report, game_content_sha256
from hockey_model.model_report_index import add_build, index_entry

_LATEST = "2026-11-04T22:20:13.000000+00:00"
GENERATED_AT = "2026-11-04T20:20:13.000000+00:00"


def test_the_first_build_of_a_day_creates_the_release(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game())
    _handoff(tmp_path, report)
    result = _publish(fakes, tmp_path)
    assert result.returncode == 0, result.stderr
    (create,) = _writes(tmp_path)
    assert create.startswith(f"gh release create {TAG} ")
    assert _name(report) in create and _INDEX in create
    assert f"--target {SHA}" in create
    # The daily report keeps the "Latest" badge of the repository.
    assert "--latest=false" in create
    entry = _uploaded_index(tmp_path)["builds"]
    assert entry == [index_entry(report, _uploaded(tmp_path, _name(report)))]


def test_a_later_build_adds_its_file_and_then_the_index(fakes: Path, tmp_path: Path) -> None:
    first = model_report(model_game())
    env, index = _release(tmp_path, first)
    later = model_report(model_game(expected_goals=None), generated_at=LATER)
    _handoff(tmp_path, later, index)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    report_upload, index_upload = _writes(tmp_path)
    assert report_upload.endswith(_name(later))
    assert "--clobber" not in report_upload
    assert _INDEX in index_upload and "--clobber" in index_upload
    assert [b["file"] for b in _uploaded_index(tmp_path)["builds"]] == [
        _name(first),
        _name(later),
    ]


def test_the_publish_runs_no_package_code(fakes: Path, tmp_path: Path) -> None:
    _handoff(tmp_path, model_report(model_game()))
    assert _publish(fakes, tmp_path).returncode == 0
    assert not [c for c in _calls(tmp_path) if c.startswith("uv ")]


def test_a_game_that_started_since_the_build_is_removed(fakes: Path, tmp_path: Path) -> None:
    started = model_game(1, start_utc=PAST)
    ahead = model_game(2, expected_goals={"home": 3.0, "away": 1e-7, "basis": "recent_form"})
    report = model_report(started, ahead)
    _handoff(tmp_path, report)
    result = _publish(fakes, tmp_path)
    assert result.returncode == 0, result.stderr
    data = _uploaded(tmp_path, _name(report))
    published = json.loads(data)
    check_model_report(published)
    assert [g["game_id"] for g in published["games"]] == [2]
    # jq wrote the file again. A changed number would change the hash of the game.
    assert game_content_sha256(published["games"][0]) == ahead["content_sha256"]
    assert _uploaded_index(tmp_path)["builds"] == [index_entry(published, data)]
    assert _uploaded_index(tmp_path)["builds"][0]["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_build_with_no_game_left_publishes_nothing(fakes: Path, tmp_path: Path) -> None:
    _handoff(tmp_path, model_report(model_game(start_utc=PAST)))
    result = _publish(fakes, tmp_path)
    assert result.returncode == 0, result.stderr
    assert _writes(tmp_path) == []
    assert "::notice::" in result.stderr


def test_a_late_entry_that_another_run_published_is_removed(fakes: Path, tmp_path: Path) -> None:
    """A game gets one late entry, even when two builds saw it with none."""
    late = model_game(1, start_utc=PAST, made_after_start=True)
    report = model_report(late, model_game(2), generated_at=_LATEST)
    _handoff(tmp_path, report)
    env, _ = _release(tmp_path, model_report(late, generated_at=LATER))
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    published = json.loads(_uploaded(tmp_path, _name(report)))
    assert [g["game_id"] for g in published["games"]] == [2]


def test_a_late_entry_with_no_earlier_entry_is_published(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game(1, start_utc=PAST, made_after_start=True))
    _handoff(tmp_path, report)
    assert _publish(fakes, tmp_path).returncode == 0
    assert len(_uploaded_index(tmp_path)["builds"][0]["games"]) == 1


@pytest.mark.parametrize(
    ("newest", "published"),
    [
        # Another run published the same numbers after this build compared.
        (model_report(model_game(1), generated_at=LATER), False),
        (model_report(model_game(1, expected_goals=None), generated_at=LATER), True),
        (model_report(model_game(1), generated_at=LATER, level=0.9), True),
        # Game 2 is ahead, and this build no longer lists it.
        (model_report(model_game(1), model_game(2), generated_at=LATER), True),
        # Game 2 started, so a build without it says nothing new.
        (model_report(model_game(1), model_game(2, start_utc=PAST), generated_at=LATER), False),
    ],
)
def test_the_build_is_compared_with_the_release_again(
    fakes: Path, tmp_path: Path, newest: dict[str, Any], published: bool
) -> None:
    _handoff(tmp_path, model_report(model_game(1), generated_at=_LATEST))
    env, _ = _release(tmp_path, newest)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert bool(_writes(tmp_path)) is published


def test_a_game_that_started_early_did_not_leave_the_day(fakes: Path, tmp_path: Path) -> None:
    """The build still lists the game, so nothing left, even when the upload removes its entry."""
    report = model_report(model_game(1), model_game(2, start_utc=PAST), generated_at=_LATEST)
    _handoff(tmp_path, report)
    # The newest build knows game 2 under its old start, which is still ahead.
    env, _ = _release(tmp_path, model_report(model_game(1), model_game(2), generated_at=LATER))
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert _writes(tmp_path) == []


@pytest.mark.parametrize(
    "filter_text",
    [
        "[.builds[].games[].game_id] | unique",
        ".games | length",
        "length",
        "{\n  schema_version",
    ],
)
def test_a_jq_failure_names_the_step_and_publishes_nothing(
    fakes: Path, tmp_path: Path, filter_text: str
) -> None:
    """Under set -e a bare jq failure would stop the script with no word about the release."""
    real = shutil.which("jq")
    shim = fakes / "jq"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'for arg in "$@"; do\n'
        '  if [[ "$arg" == "$FAKE_JQ_FAIL"* ]]; then echo "jq boom" >&2; exit 5; fi\n'
        "done\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env, index = _release(tmp_path, model_report(model_game()))
    later = model_report(model_game(expected_goals=None), generated_at=LATER)
    _handoff(tmp_path, later, index)
    result = _publish(fakes, tmp_path, FAKE_JQ_FAIL=filter_text, **env)
    assert result.returncode == 1
    assert "Nothing was published" in result.stderr
    assert _writes(tmp_path) == []


def test_an_index_larger_than_an_argument_still_takes_a_build(fakes: Path, tmp_path: Path) -> None:
    """Linux caps one argument at 128 KiB, and an index of a busy day can pass that."""
    games = [
        {
            "game_id": game_id,
            "content_sha256": f"{game_id:064x}",
            "as_of": GENERATED_AT,
            "made_after_start": False,
            "start_utc": AHEAD,
        }
        for game_id in range(1, 61)
    ]
    builds = [
        {
            "file": f"model-report-{DAY}-{n // 60:02d}{n % 60:02d}00Z.json",
            "sha256": f"{n:064x}",
            "generated_at": f"{DAY}T{n // 60:02d}:{n % 60:02d}:00.000000+00:00",
            "schema_version": 1,
            "code_sha": None,
            "header_sha256": "0" * 64,
            "games": games,
        }
        for n in range(1, 300)
    ]
    index = {"schema_version": 1, "date": DAY, "builds": builds}
    remote = tmp_path / "remote"
    remote.mkdir()
    (remote / _INDEX).write_text(json.dumps(index), encoding="utf-8")
    assert (remote / _INDEX).stat().st_size > 2_000_000
    env = {"FAKE_RELEASES": f"{TAG}\n", "FAKE_ASSETS": _INDEX, "FAKE_REMOTE_DIR": str(remote)}
    report = model_report(model_game(1, expected_goals=None), generated_at=_LATEST)
    _handoff(tmp_path, report)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert len(_uploaded_index(tmp_path)["builds"]) == len(builds) + 1


def _tamper_entry(out: Path, change: dict[str, Any]) -> None:
    """Change entry.json, and sum it again, as a build job that was taken over could."""
    path = out / "entry.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}))
    names = ["entry.json", *(p.name for p in out.glob("model-report-*.json"))]
    sums = [f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in names]
    (out / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        {"games": []},
        {"sha256": "f" * 64},
        {"generated_at": "2026-11-04T23:59:59.000000+00:00"},
        {"code_sha": "0" * 40},
        {"extra": "field"},
        {"header_sha256": "not a hash"},
    ],
)
def test_an_entry_that_does_not_describe_the_report_stops_the_publish(
    fakes: Path, tmp_path: Path, change: dict[str, Any]
) -> None:
    out = _handoff(tmp_path, model_report(model_game()))
    _tamper_entry(out, change)
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert "entry.json" in result.stderr
    assert _writes(tmp_path) == []


def test_the_entry_is_made_from_the_report_and_the_header_hash(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game(1, start_utc=PAST), model_game(2))
    _handoff(tmp_path, report)
    assert _publish(fakes, tmp_path).returncode == 0
    data = _uploaded(tmp_path, _name(report))
    assert _uploaded_index(tmp_path)["builds"] == [index_entry(json.loads(data), data)]


def test_an_index_that_fails_the_schema_rules_stops_the_publish(
    fakes: Path, tmp_path: Path
) -> None:
    """A bad index on the release would make every later build of the day fail."""
    env, index = _release(tmp_path, model_report(model_game()))
    assert index is not None
    bad = {**index, "builds": [{**index["builds"][0], "code_sha": "not a commit"}]}
    (tmp_path / "remote" / _INDEX).write_text(json.dumps(bad), encoding="utf-8")
    _handoff(tmp_path, model_report(model_game(expected_goals=None), generated_at=LATER), index)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 1
    assert "not an index" in result.stderr
    assert _writes(tmp_path) == []


def test_a_build_older_than_the_newest_on_the_release_is_not_published(
    fakes: Path, tmp_path: Path
) -> None:
    """Another run published a newer build after this one was made."""
    _handoff(tmp_path, model_report(model_game(1), model_game(3)))
    env, _ = _release(tmp_path, model_report(model_game(1), model_game(2), generated_at=LATER))
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert _writes(tmp_path) == []
    assert "newer build" in result.stderr


def _at(hour: int) -> str:
    return f"2026-11-04T{hour:02d}:00:00.000000+00:00"


def test_a_build_whose_entries_all_started_still_records_a_game_that_left(
    fakes: Path, tmp_path: Path
) -> None:
    """The newest file would list a game that left, so an empty file says that it is gone."""
    history = model_report(model_game(3), model_game(1), generated_at=_at(4))
    other = model_report(model_game(1), model_game(4), generated_at=_at(2))
    late = [model_game(i, start_utc=PAST, made_after_start=True) for i in (3, 4)]
    candidate = model_report(*late, generated_at=_at(19))
    _, before = _release(tmp_path / "before", history)
    _handoff(tmp_path, candidate, before)
    env, _ = _release(tmp_path, history, other)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    published = json.loads(_uploaded(tmp_path, _name(candidate)))
    assert [game["game_id"] for game in published["games"]] == []


def test_an_emptied_build_with_no_score_day_read_is_not_published(
    fakes: Path, tmp_path: Path
) -> None:
    history = model_report(model_game(3), model_game(1), generated_at=_at(4))
    other = model_report(model_game(1), model_game(4), generated_at=_at(2))
    late = [model_game(i, start_utc=PAST, made_after_start=True) for i in (3, 4)]
    candidate = model_report(*late, generated_at=_at(19), score_day=None)
    _, before = _release(tmp_path / "before", history)
    out = _handoff(tmp_path, candidate, before)
    assert (out / "entry.json").exists()
    env, _ = _release(tmp_path, history, other)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert _writes(tmp_path) == []


def test_a_changed_byte_stops_the_publish(fakes: Path, tmp_path: Path) -> None:
    report = model_report(model_game())
    out = _handoff(tmp_path, report)
    with (out / _name(report)).open("a", encoding="utf-8") as stream:
        stream.write(" ")
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert _writes(tmp_path) == []


@pytest.mark.parametrize("name", ["entry.json", "report"])
def test_a_file_that_the_sums_do_not_list_stops_the_publish(
    fakes: Path, tmp_path: Path, name: str
) -> None:
    report = model_report(model_game())
    sums = _handoff(tmp_path, report) / "SHA256SUMS"
    target = _name(report) if name == "report" else name
    lines = sums.read_text(encoding="utf-8").splitlines()
    sums.write_text(
        "".join(f"{line}\n" for line in lines if not line.endswith(f"  {target}")),
        encoding="utf-8",
    )
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert target in result.stderr
    assert _writes(tmp_path) == []


@pytest.mark.parametrize(("same", "code"), [(True, 0), (False, 1)])
def test_a_file_name_that_the_release_holds_is_never_replaced(
    fakes: Path, tmp_path: Path, same: bool, code: int
) -> None:
    report = model_report(model_game())
    out = _handoff(tmp_path, report)
    remote = tmp_path / "remote"
    remote.mkdir()
    data = (out / _name(report)).read_bytes() if same else b"other bytes"
    (remote / _name(report)).write_bytes(data)
    # The index lists the name with other numbers, so the build still differs from it.
    other = model_report(model_game(expected_goals=None))
    index = add_build(None, DAY, index_entry(other, data))
    (remote / _INDEX).write_text(json.dumps(index), encoding="utf-8")
    result = _publish(
        fakes,
        tmp_path,
        FAKE_RELEASES=f"{TAG}\n",
        FAKE_ASSETS=f"{_name(report)}\n{_INDEX}",
        FAKE_REMOTE_DIR=str(remote),
    )
    assert result.returncode == code, result.stderr
    if same:
        (upload,) = _writes(tmp_path)
        assert _INDEX in upload
    else:
        assert _writes(tmp_path) == []
        assert "never replaced" in result.stderr


@pytest.mark.parametrize("with_index", [True, False])
def test_a_report_file_outside_the_index_stops_the_publish(
    fakes: Path, tmp_path: Path, with_index: bool
) -> None:
    env, _ = _release(tmp_path, model_report(model_game()), with_index=with_index)
    orphan = _name(model_report(generated_at=LATER))
    env["FAKE_ASSETS"] += f"\n{orphan}"
    _handoff(tmp_path, model_report(model_game(), generated_at=_LATEST))
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 1
    assert "does not list" in result.stderr
    assert _writes(tmp_path) == []


def test_a_rebuilt_index_repairs_the_release(fakes: Path, tmp_path: Path) -> None:
    first = model_report(model_game())
    env, index = _release(tmp_path, first, with_index=False)
    # The build adds nothing, so the repair is the only upload.
    _handoff(tmp_path, model_report(model_game(), generated_at=LATER), index, rebuilt=True)
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    (upload,) = _writes(tmp_path)
    assert _INDEX in upload and "--clobber" in upload
    assert _uploaded_index(tmp_path) == index


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "f" * 64},
        {"games": []},
        {"generated_at": "2026-11-04T23:59:59.000000+00:00"},
        {"code_sha": "0" * 40},
    ],
)
def test_a_rebuilt_index_that_contradicts_a_release_file_is_refused(
    fakes: Path, tmp_path: Path, change: dict[str, Any]
) -> None:
    """The build job made the index, so the write job checks it against the files it replaces."""
    first = model_report(model_game())
    env, index = _release(tmp_path, first, with_index=False)
    assert index is not None
    out = _handoff(tmp_path, model_report(model_game(), generated_at=LATER), index, rebuilt=True)
    rebuilt = json.loads((out / "index-rebuilt.json").read_text(encoding="utf-8"))
    rebuilt["builds"][0] = {**rebuilt["builds"][0], **change}
    (out / "index-rebuilt.json").write_text(json.dumps(rebuilt), encoding="utf-8")
    sums = [
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n"
        for n in ["index-rebuilt.json"]
    ]
    (out / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 1
    assert "does not match" in result.stderr
    assert _writes(tmp_path) == []


def test_a_rebuilt_index_is_checked_against_the_schema_before_a_name_reaches_a_download(
    fakes: Path, tmp_path: Path
) -> None:
    """A file name in the rebuilt index is a download pattern, so the name rules come first."""
    first = model_report(model_game())
    env, index = _release(tmp_path, first, with_index=False)
    assert index is not None
    out = _handoff(tmp_path, model_report(model_game(), generated_at=LATER), index, rebuilt=True)
    rebuilt = json.loads((out / "index-rebuilt.json").read_text(encoding="utf-8"))
    rebuilt["builds"].append({**rebuilt["builds"][0], "file": "model-report-*"})
    (out / "index-rebuilt.json").write_text(json.dumps(rebuilt), encoding="utf-8")
    digest = hashlib.sha256((out / "index-rebuilt.json").read_bytes()).hexdigest()
    (out / "SHA256SUMS").write_text(f"{digest}  index-rebuilt.json\n", encoding="utf-8")
    result = _publish(fakes, tmp_path, **env)
    assert result.returncode == 1
    assert "follows model_report_index.schema.json" in result.stderr
    assert _writes(tmp_path) == []


def test_a_rebuilt_index_takes_the_new_build_too(fakes: Path, tmp_path: Path) -> None:
    first = model_report(model_game())
    env, index = _release(tmp_path, first, with_index=False)
    later = model_report(model_game(expected_goals=None), generated_at=LATER)
    _handoff(tmp_path, later, index, rebuilt=True)
    assert _publish(fakes, tmp_path, **env).returncode == 0
    assert [b["file"] for b in _uploaded_index(tmp_path)["builds"]] == [
        _name(first),
        _name(later),
    ]


def test_an_empty_build_with_no_score_day_read_is_refused(fakes: Path, tmp_path: Path) -> None:
    report = model_report()
    out = _handoff(tmp_path, report)
    path = out / _name(report)
    path.write_text(json.dumps({**report, "score_day": None}), encoding="utf-8")
    sums = [
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n"
        for n in (path.name, "entry.json")
    ]
    (out / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert "score_day" in result.stderr
    assert _writes(tmp_path) == []


def test_an_empty_build_with_a_score_day_read_is_published(fakes: Path, tmp_path: Path) -> None:
    _handoff(tmp_path, model_report())
    assert _publish(fakes, tmp_path).returncode == 0
    assert _uploaded_index(tmp_path)["builds"][0]["games"] == []


def test_a_handoff_with_no_complete_marker_publishes_nothing(fakes: Path, tmp_path: Path) -> None:
    (_handoff(tmp_path, model_report(model_game())) / "complete").unlink()
    result = _publish(fakes, tmp_path)
    assert result.returncode == 1
    assert _writes(tmp_path) == []


@pytest.mark.parametrize(
    "failure",
    [{"FAKE_GH_FAIL": "1"}, {"FAKE_DOWNLOAD_FAIL": "1"}, {"FAKE_DOWNLOAD_EMPTY": "1"}],
)
def test_a_failed_release_read_publishes_nothing(
    fakes: Path, tmp_path: Path, failure: dict[str, str]
) -> None:
    env, index = _release(tmp_path, model_report(model_game()))
    _handoff(tmp_path, model_report(model_game(expected_goals=None), generated_at=LATER), index)
    result = _publish(fakes, tmp_path, **env, **failure)
    assert result.returncode == 1
    assert _writes(tmp_path) == []


@pytest.mark.parametrize("verb", ["create", "upload"])
def test_a_failed_release_write_says_how_to_go_on(fakes: Path, tmp_path: Path, verb: str) -> None:
    env: dict[str, str] = {}
    index = None
    if verb == "upload":
        env, index = _release(tmp_path, model_report(model_game()))
    _handoff(tmp_path, model_report(model_game(expected_goals=None), generated_at=LATER), index)
    result = _publish(fakes, tmp_path, FAKE_WRITE_FAIL=verb, **env)
    assert result.returncode == 1
    assert "Run the workflow again" in result.stderr


def _deletes(tmp_path: Path) -> list[str]:
    return [c for c in _calls(tmp_path) if c.startswith("gh release delete")]


def test_a_failed_create_deletes_the_draft_that_it_left(fakes: Path, tmp_path: Path) -> None:
    """The tags lookup hides a draft, so the next run would create the release again and fail."""
    _handoff(tmp_path, model_report(model_game()))
    result = _publish(fakes, tmp_path, FAKE_WRITE_FAIL="create", FAKE_DRAFT_AFTER_CREATE=TAG)
    assert result.returncode == 1
    assert _deletes(tmp_path) == [f"gh release delete {TAG} --yes"]
    assert "deleted the draft" in result.stderr


def test_a_failed_create_with_no_draft_deletes_nothing(fakes: Path, tmp_path: Path) -> None:
    _handoff(tmp_path, model_report(model_game()))
    result = _publish(
        fakes, tmp_path, FAKE_WRITE_FAIL="create", FAKE_DRAFT_AFTER_CREATE="model-reports-1999"
    )
    assert result.returncode == 1
    assert _deletes(tmp_path) == []


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ({"FAKE_DELETE_FAIL": "1", "FAKE_DRAFT_AFTER_CREATE": TAG}, "delete it by hand"),
        ({"FAKE_LIST_FAIL_AFTER_CREATE": "1"}, f"delete any draft of {TAG} by hand"),
    ],
)
def test_a_draft_that_cannot_be_deleted_is_named(
    fakes: Path, tmp_path: Path, failure: dict[str, str], message: str
) -> None:
    _handoff(tmp_path, model_report(model_game()))
    result = _publish(fakes, tmp_path, FAKE_WRITE_FAIL="create", **failure)
    assert result.returncode == 1
    assert message in result.stderr


def test_a_failed_upload_deletes_no_release(fakes: Path, tmp_path: Path) -> None:
    env, index = _release(tmp_path, model_report(model_game()))
    later = model_report(model_game(expected_goals=None), generated_at=LATER)
    _handoff(tmp_path, later, index)
    result = _publish(fakes, tmp_path, FAKE_WRITE_FAIL="upload", FAKE_DRAFT_AFTER_CREATE=TAG, **env)
    assert result.returncode == 1
    assert _deletes(tmp_path) == []


@pytest.mark.parametrize("extra", [{"GH_TOKEN": ""}, {"GITHUB_SHA": ""}])
def test_a_missing_setting_exits_2(fakes: Path, tmp_path: Path, extra: dict[str, str]) -> None:
    assert _publish(fakes, tmp_path, **extra).returncode == 2


@pytest.mark.parametrize(
    "args",
    [("--nope",), ("--date", "2026-02-30", "--report-dir", "x"), ("--date", DAY), ()],
)
def test_a_bad_argument_exits_2(fakes: Path, tmp_path: Path, args: tuple[str, ...]) -> None:
    assert _run("publish-model-report.sh", _env(fakes, tmp_path), *args).returncode == 2


def test_help_prints_the_usage(fakes: Path, tmp_path: Path) -> None:
    result = _run("publish-model-report.sh", _env(fakes, tmp_path), "--help")
    assert result.returncode == 0
    assert "Usage: publish-model-report.sh" in result.stdout
