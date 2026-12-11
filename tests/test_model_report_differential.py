"""The jq rules of the write job give the same answer as the Python rules of the build (#453).

Both implement rules 2 and 3 of docs/design/model-report.md. A build is prepared against one
state of the release. Then another run publishes, and the write job meets the new state. The
Python rules, run over the same file and the same new state, must decide the same way.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, event, given, settings
from hypothesis import strategies as st
from model_publish_support import handoff, publish, release, report_name, uploaded, writes
from model_report_support import AHEAD, PAST, model_game, model_report, save_report

from hockey_model.model_report_publish import prepare_publish
from hockey_model.types import HockeyModelError

pytestmark = pytest.mark.filterwarnings("ignore")

_HOURS = st.lists(st.integers(1, 22), min_size=4, max_size=4, unique=True)
# One game in one build: its id, whether it started, and which of two sets of numbers it holds.
_GAME = st.tuples(st.integers(1, 4), st.booleans(), st.booleans())
_GAMES = st.lists(_GAME, max_size=4, unique_by=lambda game: game[0])


def _report(games: list[tuple[int, bool, bool]], hour: int, level: float) -> dict[str, Any]:
    entries = [
        model_game(
            game_id,
            start_utc=PAST if started else AHEAD,
            made_after_start=started,
            expected_goals=None if variant else {"home": 3.0, "away": 2.5, "basis": "recent_form"},
        )
        for game_id, started, variant in games
    ]
    at = f"2026-11-04T{hour:02d}:00:00.000000+00:00"
    return model_report(*entries, generated_at=at, level=level)


@settings(
    # DIFFERENTIAL_EXAMPLES raises the count for a deeper local search.
    max_examples=int(os.environ.get("DIFFERENTIAL_EXAMPLES", "40")),
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(
    hours=_HOURS,
    history=st.lists(_GAMES, max_size=2),
    other=st.one_of(st.none(), _GAMES),
    built=_GAMES,
    levels=st.lists(st.sampled_from([0.8, 0.9]), min_size=4, max_size=4),
)
def test_the_write_job_decides_as_the_build_does(
    fakes: Path,
    tmp_path_factory: pytest.TempPathFactory,
    hours: list[int],
    history: list[list[tuple[int, bool, bool]]],
    other: list[tuple[int, bool, bool]] | None,
    built: list[tuple[int, bool, bool]],
    levels: list[float],
) -> None:
    root = tmp_path_factory.mktemp("differential")
    earlier = [_report(games, hours[n], levels[n]) for n, games in enumerate(history)]
    candidate = _report(built, hours[2], levels[2])
    # The build prepared the candidate against the history, and then another run published.
    _, before = release(root / "before", *earlier)
    out = handoff(root / "prepare", candidate, before)
    assume((out / "SHA256SUMS").exists())
    file = next(out.glob("model-report-*.json"))
    later = [*earlier, _report(other, hours[3], levels[3])] if other is not None else earlier
    env, after = release(root / "after", *later)
    # The Python rules, over the file that the build wrote and the state that the job meets.
    answer = _python_answer(file, _index_file(root, after), root / "python")
    result = publish(fakes, root / "prepare", **env)
    assert result.returncode == 0, result.stderr
    published = writes(root / "prepare") != []
    event(f"python says {answer['reason']}")
    event(f"script publishes: {published}")
    assert published == answer["publish"], (answer, result.stderr)
    if published:
        data = json.loads(uploaded(root / "prepare", report_name(candidate)))
        kept = [game["game_id"] for game in data["games"]]
        assert kept == [game["game_id"] for game in _view(root / "python", answer)]


def _python_answer(file: Path, index: Path | None, out: Path) -> dict[str, Any]:
    """Return the decision of the Python rules, where a refused build counts as not published."""
    try:
        return prepare_publish(file, index, out, rebuilt=False)
    except HockeyModelError:
        # The write job skips such a build, as the build job fails it.
        return {"publish": False, "reason": "refused", "file": None}


def _index_file(root: Path, index: dict[str, Any] | None) -> Path | None:
    if index is None:
        return None
    path = root / "after-index.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    return path


def _view(out: Path, answer: dict[str, Any]) -> list[dict[str, Any]]:
    return json.loads((out / answer["file"]).read_text(encoding="utf-8"))["games"]


def test_the_helpers_agree_on_a_plain_build(fakes: Path, tmp_path: Path) -> None:
    """A fixed example, so a break of the property test is easy to read."""
    report = model_report(model_game(1), model_game(2))
    out = handoff(tmp_path / "prepare", report, None)
    file = save_report(model_report(model_game(1), model_game(2)), tmp_path / "again")
    answer = prepare_publish(file, None, tmp_path / "python", rebuilt=False)
    assert answer["publish"] is True
    assert publish(fakes, tmp_path / "prepare").returncode == 0
    assert writes(tmp_path / "prepare") != []
    assert (out / "SHA256SUMS").exists()
