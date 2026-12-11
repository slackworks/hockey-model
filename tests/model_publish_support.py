"""Helpers for the tests of publish-model-report.sh: a handoff, a fake release, and a run."""

import json
import subprocess
from pathlib import Path
from typing import Any

from model_report_support import DAY, TAG, save_report
from report_script_support import _calls, _env, _run

from hockey_model.model_report_index import add_build, check_model_report_index, index_entry
from hockey_model.model_report_publish import prepare_publish

INDEX_NAME = f"index-{DAY}.json"


def handoff(
    tmp_path: Path,
    report: dict[str, Any],
    index: dict[str, Any] | None = None,
    *,
    rebuilt: bool = False,
) -> Path:
    """Run the real prepare step over ``report`` and return the handoff directory."""
    built = save_report(report, tmp_path / "built")
    index_path = None
    if index is not None:
        index_path = tmp_path / "built" / "index.json"
        index_path.write_text(json.dumps(index), encoding="utf-8")
    out = tmp_path / "handoff"
    prepare_publish(built, index_path, out, rebuilt=rebuilt)
    (out / "complete").touch()
    return out


def release(
    tmp_path: Path, *reports: dict[str, Any], with_index: bool = True
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Return the environment of a release that holds ``reports``, and its index."""
    remote = tmp_path / "remote"
    remote.mkdir(parents=True, exist_ok=True)
    index = None
    names = []
    for report in reports:
        path = save_report(report, remote)
        names.append(path.name)
        index = add_build(index, DAY, index_entry(report, path.read_bytes()))
    if with_index and index is not None:
        (remote / INDEX_NAME).write_text(json.dumps(index), encoding="utf-8")
        names.append(INDEX_NAME)
    env = {
        "FAKE_RELEASES": f"{TAG}\n",
        "FAKE_ASSETS": "\n".join(names),
        "FAKE_REMOTE_DIR": str(remote),
    }
    return env, index


def publish(fakes: Path, tmp_path: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    """Run publish-model-report.sh over the handoff of ``tmp_path``."""
    env = _env(fakes, tmp_path, **extra)
    args = ("--date", DAY, "--report-dir", str(tmp_path / "handoff"))
    return _run("publish-model-report.sh", env, *args)


def writes(tmp_path: Path) -> list[str]:
    """Return the release calls of the run that change the release."""
    verbs = ("gh release upload", "gh release create", "gh release edit", "gh release delete")
    return [c for c in _calls(tmp_path) if c.startswith(verbs)]


def uploaded(tmp_path: Path, name: str) -> bytes:
    """Return the bytes of the file that the run prepared for upload."""
    return (tmp_path / "handoff" / "upload" / name).read_bytes()


def uploaded_index(tmp_path: Path) -> dict[str, Any]:
    """Return the index that the run prepared for upload, after the schema check."""
    index = json.loads(uploaded(tmp_path, INDEX_NAME))
    check_model_report_index(index)
    return index


def report_name(report: dict[str, Any]) -> str:
    """Return the file name of the build of ``report``."""
    return f"model-report-{DAY}-{report['generated_at'][11:19].replace(':', '')}Z.json"
