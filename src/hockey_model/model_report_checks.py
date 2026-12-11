"""The checks that a model report passes before an upload (#453).

The schema cannot state these rules. docs/design/model-report.md lists them under
"Checks before an upload".
"""

import math
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

from hockey_model.model_report import check_model_report, model_report_file
from hockey_model.types import HockeyModelError

_SUM_TOLERANCE = 1e-6
# The two sides of an interval come from separate float operations.
_ROUNDING = 1e-9
# The distributions whose value is a difference, so it can be negative.
_SIGNED = frozenset({"margin", "plus_minus"})
# The Unicode characters that change the direction of the text around them.
_DIRECTION = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def check_upload(report: Mapping[str, Any], file_name: str) -> None:
    """Raise ``HockeyModelError`` unless ``report`` can be published under ``file_name``.

    The message names every rule that the report breaks.
    """
    check_model_report(report)
    problems = [
        *_file_problems(report, file_name),
        *(p for game in report["games"] for p in _game_problems(game)),
        *_distribution_problems(report),
        *_model_problems(report),
        *_text_problems(report),
    ]
    if problems:
        raise HockeyModelError(
            f"model report {file_name} cannot be published: {'; '.join(problems)}; "
            "fix the producer, then build the report again"
        )


def _file_problems(report: Mapping[str, Any], file_name: str) -> Iterator[str]:
    expected = model_report_file(report)
    if file_name != expected:
        yield f"the file name must be {expected}, from the date and generated_at of the report"
    seen: set[int] = set()
    for game in report["games"]:
        if game["game_id"] in seen:
            yield f"game_id {game['game_id']} appears twice"
        seen.add(game["game_id"])
    if not report["games"] and report.get("score_day") is None:
        yield "the report has no game and no score_day read, so the games of the day may be missing"


def _sum_problem(label: str, values: list[float]) -> Iterator[str]:
    total = math.fsum(values)
    if abs(total - 1.0) > _SUM_TOLERANCE:
        yield f"{label} {total:.7g}, not 1"


def _game_problems(game: Mapping[str, Any]) -> Iterator[str]:
    label = f"game {game['game_id']}"
    win = game["win"]
    if win is not None:
        yield from _sum_problem(
            f"{label}: win.home and win.away sum to", [win["home"], win["away"]]
        )
        yield from _interval_problems(label, win)
    score = game.get("score")
    if score is not None:
        results = list(score["regulation_result"].values())
        yield from _sum_problem(f"{label}: regulation_result sums to", results)


def _interval_problems(label: str, win: Mapping[str, Any]) -> Iterator[str]:
    interval = win["interval"]
    if interval is None:
        return
    for side in ("home", "away"):
        low, high = interval[f"{side}_low"], interval[f"{side}_high"]
        if not low - _ROUNDING <= win[side] <= high + _ROUNDING:
            yield f"{label}: the {side} interval {low}..{high} does not hold {win[side]}"


def _distributions(node: Any, name: str = "") -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield each distribution below ``node`` with the key that holds it."""
    if isinstance(node, Mapping):
        if "pmf" in node:
            yield name, node
        for key, value in node.items():
            yield from _distributions(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _distributions(value, name)


def _distribution_problems(report: Mapping[str, Any]) -> Iterator[str]:
    for name, found in _distributions(report["games"]):
        yield from _sum_problem(f"the pmf of {name} sums to", found["pmf"])
        if name not in _SIGNED and (found["min"] < 0 or found["mean"] < 0):
            yield f"{name} is a count, so its min and mean cannot be negative"


def _blocks(game: Mapping[str, Any]) -> Iterator[str]:
    """Yield the model that each block of ``game`` needs."""
    if game.get("score") is not None:
        yield "score"
    sides = (game["goalies"] or {}).values()
    if any(goalie.get("forecast") is not None for side in sides for goalie in side):
        yield "goalie"
    if game.get("skaters") is not None:
        yield "player"


def _model_problems(report: Mapping[str, Any]) -> Iterator[str]:
    needed = {name for game in report["games"] for name in _blocks(game)}
    for name in sorted(needed - set(report["models"])):
        yield f"a game holds a {name} block, so the report needs models.{name}"


def _strings(node: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Yield each string below ``node``, keys included, with its JSON path."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, Mapping):
        for key, value in node.items():
            yield f"{path} key", key
            yield from _strings(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _strings(value, f"{path}[{index}]")


def _unsafe(character: str) -> bool:
    return character in _DIRECTION or unicodedata.category(character) == "Cc"


def _text_problems(report: Mapping[str, Any]) -> Iterator[str]:
    for path, text in _strings(report):
        if any(map(_unsafe, text)):
            # repr, so the message itself carries no raw control character.
            yield f"{path!r} holds a control or text direction character: {text!r}"
