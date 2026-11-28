"""The games that a record spends: its cutoff instant, and the floor it sets for later looks.

A confirmation look and a consumer look read the same cohort, so a game that either one reads
is spent for every later look. Design: docs/design/promotion-bar.md
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from hockey_model.experiments.models import (
    SPENDING_COHORTS,
    STATUS_WITHDRAWN,
    ConsumerResult,
    ExperimentRecord,
)
from hockey_model.experiments.schemas import DATE_PATTERN, MANIFEST_LINE_PATTERN, VERSION_PATTERN
from hockey_model.game_day import game_day_window
from hockey_model.types import HockeyModelError

_CUTOFF_SHAPE = re.compile(DATE_PATTERN)
_MANIFEST_LINE = re.compile(MANIFEST_LINE_PATTERN)
_VERSION = re.compile(VERSION_PATTERN)


def cutoff_instant(record: ExperimentRecord) -> datetime:
    """Return the instant after which games are in the cohort.

    ``data_cutoff`` means "data through this day": the candidate may have used any game of that
    Eastern game day (see game_day.py). The instant is the last microsecond of that game day,
    and the cohort holds the games that start after it. Game starts are stored in UTC.
    """
    problem = (
        f"experiment {record.id!r}: data_cutoff {record.data_cutoff!r} is not a YYYY-MM-DD date"
    )
    if not _CUTOFF_SHAPE.fullmatch(record.data_cutoff):
        raise HockeyModelError(problem)
    try:
        closes = game_day_window(date.fromisoformat(record.data_cutoff))[1]
        return closes - timedelta(microseconds=1)
    except ValueError as exc:
        raise HockeyModelError(problem) from exc


def latest_data_cutoff(records: Sequence[ExperimentRecord]) -> tuple[datetime, str] | None:
    """Return the latest cutoff instant of ``records`` and the id that set it, or None.

    Only a confirmation or a consumer record spends games, because both read the confirmation
    cohort. An exploration record reads seasons that are already spent, so its cutoff says
    nothing about the confirmation games. A withdrawn record never ran, so it spends none. A
    record that has not run still spends the games it is registered to read, because a later
    look cannot wait to see whether it ran.
    """
    spent = [r for r in records if r.cohort in SPENDING_COHORTS and r.status != STATUS_WITHDRAWN]
    if not spent:
        return None
    instant, record = max(((cutoff_instant(r), r.id) for r in spent), key=lambda pair: pair[0])
    return instant, record


def spent_floor(records: Sequence[ExperimentRecord], record_id: str) -> tuple[datetime, str] | None:
    """Return the cutoff floor that the other records set for ``record_id``, or None.

    The next look scores only the games after the latest cutoff of every other registered
    record, so no two looks read the same game.
    """
    others = [r for r in records if r.id != record_id]
    return latest_data_cutoff(others)


def text_sha256(text: str) -> str:
    """Return the SHA-256 hex digest of ``text``, as the registry records a frozen text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def consumer_problems(record: ExperimentRecord) -> list[str]:
    """Return why the frozen files of a consumer record do not hold what they claim.

    Each check names the field and the fix. A consumer record names files that hockey-model
    cannot read, so the hash is the only way to know that the frozen text is the one scored.
    """
    consumer = record.consumer
    if consumer is None:
        return [
            f"a {record.cohort} record needs a consumer object; add the repository, the "
            "issue, the protocol, and the game manifest"
        ]
    problems = []
    if text_sha256(consumer.protocol) != consumer.protocol_sha256:
        problems.append(
            f"consumer.protocol_sha256 is {consumer.protocol_sha256!r}, but the protocol text "
            f"hashes to {text_sha256(consumer.protocol)!r}; hash the frozen protocol text again"
        )
    expected = text_sha256(consumer.game_manifest)
    if expected != consumer.game_manifest_sha256:
        problems.append(
            f"consumer.game_manifest_sha256 is {consumer.game_manifest_sha256!r}, but the "
            f"manifest text hashes to {expected!r}; hash the frozen manifest text again"
        )
    if not consumer.issue.startswith(f"https://github.com/{consumer.repository}/"):
        problems.append(
            f"consumer.issue {consumer.issue!r} is not an issue or pull request of "
            f"{consumer.repository!r}; give the full URL of the issue in that repository"
        )
    problems.extend(_manifest_problems(consumer.game_manifest, record.model_version))
    problems.extend(_result_problems(record.result, consumer.repository))
    return problems


def _result_problems(result: object, repository: str) -> list[str]:
    """Return why the result of a consumer record does not belong to its own look.

    The result is a link and a hash of what the other repository reported. A link that points
    at another repository leaves hockey-model with no record of the look that read the games.
    """
    if result is None:
        return []
    if not isinstance(result, ConsumerResult):
        return [
            "a consumer record holds the consumer result, a link and a sha256, not the interval "
            "of a hockey-model run; the other repository scores the games"
        ]
    if not result.link.startswith(f"https://github.com/{repository}/"):
        return [
            f"result.link {result.link!r} is not in {repository!r}; link the report that the "
            "consumer look wrote in its own repository"
        ]
    return []


def _manifest_problems(manifest: str, model_version: str | None) -> list[str]:
    """Return why a line of the game manifest is malformed or names another model version."""
    problems: list[str] = []
    for number, line in enumerate(manifest.splitlines(), start=1):
        if not _MANIFEST_LINE.fullmatch(line):
            problems.append(
                f"consumer.game_manifest line {number} is {line!r}; write "
                "'<model_version> <game_id> <start ISO 8601 UTC>', one game on each line"
            )
            continue
        version = line.split(" ", 1)[0]
        if version != model_version or not _VERSION.fullmatch(version):
            problems.append(
                f"consumer.game_manifest line {number} names model version {version!r}, but the "
                f"record names {model_version!r}; the manifest holds the predictions of one "
                "model version"
            )
    if not manifest.strip():
        problems.append(
            "consumer.game_manifest is empty; name each game the consumer frozen a prediction for"
        )
    return problems
