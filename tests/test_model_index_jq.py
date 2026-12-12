"""The jq check of the write job agrees with the index schema (#453).

The write job runs no package code, so it cannot read the JSON Schema. scripts/model-index-valid.jq
holds the same rules, and this module keeps the two together.
"""

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from model_report_support import DAY, model_game, model_report
from mutation_copy import require_path

from hockey_model.model_report_index import add_build, check_model_report_index, index_entry
from hockey_model.types import HockeyModelError

JQ_FILE = require_path(Path(__file__).resolve().parents[1] / "scripts" / "model-index-valid.jq")


def _index() -> dict[str, Any]:
    first = model_report(model_game(1), model_game(2))
    second = model_report(model_game(1), generated_at="2026-11-04T21:20:13.000000+00:00")
    index = add_build(None, DAY, index_entry(first, b"first"))
    return add_build(index, DAY, index_entry(second, b"second"))


def _jq_accepts(index: Any) -> bool:
    result = subprocess.run(
        ["jq", "-e", "-f", str(JQ_FILE)],
        input=json.dumps(index),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


def _schema_accepts(index: Any) -> bool:
    try:
        check_model_report_index(index)
    except HockeyModelError:
        return False
    return True


def _mutated(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    index = copy.deepcopy(_index())
    node: Any = index
    for key in path[:-1]:
        node = node[key]
    if value is _DELETE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return index


_DELETE = object()
_GOOD_HASH = "a" * 64
_CASES = [
    (("schema_version",), 2),
    (("schema_version",), _DELETE),
    (("date",), "2026-1-4"),
    (("date",), "2026-11-04\n"),
    (("note",), "extra"),
    (("builds",), []),
    (("builds",), {}),
    (("builds", 0, "file"), "report-2026-11-04-202013Z.json"),
    (("builds", 0, "file"), "model-report-2026-11-04-202013Z.json\n"),
    (("builds", 0, "sha256"), "A" * 64),
    (("builds", 0, "sha256"), "a" * 63),
    (("builds", 0, "generated_at"), "2026-11-04T20:20:13+00:00"),
    (("builds", 0, "schema_version"), 0),
    (("builds", 0, "schema_version"), 1.5),
    (("builds", 0, "code_sha"), "not a commit"),
    (("builds", 0, "code_sha"), None),
    (("builds", 0, "header_sha256"), None),
    (("builds", 0, "extra"), 1),
    (("builds", 0, "games"), None),
    (("builds", 0, "games", 0, "game_id"), 0),
    (("builds", 0, "games", 0, "game_id"), "1"),
    (("builds", 0, "games", 0, "content_sha256"), _GOOD_HASH[:-1]),
    (("builds", 0, "games", 0, "made_after_start"), "false"),
    (("builds", 0, "games", 0, "start_utc"), "2999-01-01"),
    (("builds", 0, "games", 0, "extra"), 1),
    (("builds", 0, "games", 0, "as_of"), _DELETE),
    (("builds", 1, "games"), []),
    (("builds", 0, "games", 1, "game_id"), 99),
]


def test_the_check_accepts_a_valid_index() -> None:
    assert _schema_accepts(_index())
    assert _jq_accepts(_index())


@pytest.mark.parametrize(("path", "value"), _CASES)
def test_the_check_and_the_schema_give_the_same_answer(path: tuple[Any, ...], value: Any) -> None:
    index = _mutated(path, value)
    assert _jq_accepts(index) == _schema_accepts(index)


@pytest.mark.parametrize("document", [None, [], "text", 1, {}])
def test_the_check_refuses_a_document_that_is_not_an_index(document: Any) -> None:
    assert not _jq_accepts(document)
    assert not _schema_accepts(document)
