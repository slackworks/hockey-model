"""The games that a record spends: its cutoff instant, and the floor it sets for later looks.

A confirmation look and a consumer look read the same cohort, so a game that either one reads
is spent for every later look. Design: docs/design/promotion-bar.md
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from urllib.parse import unquote, urlsplit

from hockey_model.experiments.models import (
    SPENDING_COHORTS,
    STATUS_WITHDRAWN,
    ConsumerResult,
    ExperimentRecord,
)
from hockey_model.experiments.schemas import DATE_PATTERN, MANIFEST_LINE_PATTERN
from hockey_model.game_day import game_day_window
from hockey_model.types import HockeyModelError

_CUTOFF_SHAPE = re.compile(DATE_PATTERN)
_MANIFEST_LINE = re.compile(MANIFEST_LINE_PATTERN)
_MANIFEST_START = "%Y-%m-%dT%H:%M:%SZ"

# #38 keeps its 1,000-game confirmation minimum for the shared consumer protocol, so a
# consumer look that names fewer games is exploration and cannot sit at "promoted".
CONSUMER_MIN_GAMES = 1000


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
    except (ValueError, OverflowError) as exc:
        raise HockeyModelError(problem) from exc


def latest_data_cutoff(records: Sequence[ExperimentRecord]) -> datetime | None:
    """Return the latest cutoff instant of ``records``, or None when none of them spends games.

    Only a confirmation or a consumer record spends games, because both read the confirmation
    cohort. An exploration record reads seasons that are already spent, so its cutoff says
    nothing about the confirmation games. A withdrawn record never ran, so it spends none. A
    record that has not run still spends the games it is registered to read, because a later
    look cannot wait to see whether it ran.
    """
    spent = [r for r in records if r.cohort in SPENDING_COHORTS and r.status != STATUS_WITHDRAWN]
    return max((spends_through(r) for r in spent), default=None)


def spends_through(record: ExperimentRecord) -> datetime:
    """Return the start of the last game that ``record`` reads.

    A consumer record reads the games its manifest names, and the last manifest start can sit
    months after ``data_cutoff``. On a consumer record ``data_cutoff`` is the cutoff of the
    training data that built the forecasts, and the manifest holds the games the look scores.
    The floor is the later of the two, because the look really reads that game.
    """
    own = cutoff_instant(record)
    last_game = _manifest_last_start(record)
    if last_game is None or last_game <= own:
        return own
    return last_game


def _manifest_after_cutoff(record: ExperimentRecord) -> list[str]:
    """Return why a manifest names a game at or before the record's own cutoff.

    A consumer look scores games that the model did not train on. On a consumer record
    ``data_cutoff`` is the cutoff of the training data, so a game in the manifest at or before
    it is one the model already saw. 'At' counts, because the cutoff day is data the model read.
    """
    consumer = record.consumer
    if consumer is None:
        return []
    try:
        own = cutoff_instant(record)
    except HockeyModelError:
        return []  # The cutoff check names the bad date.
    for number, line in enumerate(consumer.game_manifest.splitlines(), start=1):
        if not _MANIFEST_LINE.fullmatch(line):
            continue
        try:
            start = datetime.strptime(line.split(" ")[2], _MANIFEST_START).replace(tzinfo=UTC)
        except ValueError:
            continue
        if start <= own:
            return [
                f"consumer.game_manifest line {number} names a game that starts "
                f"{line.split(' ')[2]}, at or before the data_cutoff {record.data_cutoff}; on a "
                "consumer record data_cutoff is the cutoff of the training data, so set it "
                "before the first game the look scores"
            ]
    return []


def _manifest_last_start(record: ExperimentRecord) -> datetime | None:
    """Return the latest game start of a consumer manifest, or None.

    A malformed line is skipped here, because ``consumer_problems`` reports it and the floor
    must not raise a second error for the same line.
    """
    if record.consumer is None:
        return None
    starts = []
    for line in record.consumer.game_manifest.splitlines():
        if not _MANIFEST_LINE.fullmatch(line):
            continue
        try:
            parsed = datetime.strptime(line.split(" ")[2], _MANIFEST_START)
        except ValueError:
            continue
        starts.append(parsed.replace(tzinfo=UTC))
    return max(starts, default=None)


def spent_floor(records: Sequence[ExperimentRecord], record_id: str) -> datetime | None:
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
    if not _in_repository(consumer.issue, consumer.repository):
        problems.append(
            f"consumer.issue {consumer.issue!r} is not an issue or pull request of "
            f"{consumer.repository!r}; give the full URL of the issue in that repository"
        )
    problems.extend(_manifest_problems(consumer.game_manifest, record.model_version))
    problems.extend(_manifest_after_cutoff(record))
    problems.extend(_result_problems(record.result, consumer.repository))
    return problems


def _in_repository(url: str, repository: str) -> bool:
    """Return True when ``url`` names a path inside ``repository`` on github.com.

    A prefix test reads ``https://github.com/o/r/../../other`` as a link into ``o/r``, because
    the path resolves to another repository. The comparison splits the path instead, so the
    first two segments must be the repository and no segment may step up a level. A segment is
    percent-decoded first, because ``%2e%2e`` steps up a level in the same way.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "github.com":
        return False
    segments = [unquote(segment) for segment in parts.path.split("/")]
    if len(segments) < 4 or segments[0] != "":
        return False
    if ".." in segments or "." in segments:
        return False
    return "/".join(segments[1:3]) == repository


def _result_problems(result: object, repository: str) -> list[str]:
    """Return why the result of a consumer record does not belong to its own look.

    The result is a link and a hash of what the other repository reported. A link that points
    at another repository leaves hockey-model with no record of the look that read the games.
    The hash names the report, and hockey-model cannot read the other repository, so the link
    is the only part of the result that this check can verify.
    """
    if result is None:
        return []
    if not isinstance(result, ConsumerResult):
        return [
            "a consumer record holds the consumer result, a link and a sha256, not the interval "
            "of a hockey-model run; the other repository scores the games"
        ]
    if not _in_repository(result.link, repository):
        return [
            f"result.link {result.link!r} is not in {repository!r}; link the report that the "
            "consumer look wrote in its own repository"
        ]
    return []


def _manifest_problems(manifest: str, model_version: str | None) -> list[str]:
    """Return why a line of the game manifest is malformed or names another model version."""
    problems: list[str] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(manifest.splitlines(), start=1):
        if not _MANIFEST_LINE.fullmatch(line):
            problems.append(
                f"consumer.game_manifest line {number} is {line!r}; write "
                "'<model_version> <game_id> <start ISO 8601 UTC>', one game on each line"
            )
            continue
        version, game_id, start = line.split(" ")
        if version != model_version:
            problems.append(
                f"consumer.game_manifest line {number} names model version {version!r}, but the "
                f"record names {model_version!r}; the manifest holds the predictions of one "
                "model version"
            )
        # The pattern bounds the shape only, so the calendar date and the clock range are
        # checked here, where the message can name the line and the fix.
        try:
            datetime.strptime(start, _MANIFEST_START).replace(tzinfo=UTC)
        except ValueError:
            problems.append(
                f"consumer.game_manifest line {number} has the start {start!r}, which is not a "
                "real UTC date and time; write the start of a game that a prediction exists for"
            )
        if game_id in seen:
            problems.append(
                f"consumer.game_manifest line {number} repeats game {game_id}, which line "
                f"{seen[game_id]} already names; name each game one time"
            )
        else:
            seen[game_id] = number
    if not manifest.strip():
        problems.append(
            "consumer.game_manifest is empty; name each game the consumer frozen a prediction for"
        )
    elif len(seen) < CONSUMER_MIN_GAMES:
        problems.append(
            f"consumer.game_manifest names {len(seen)} games, but a consumer look needs "
            f"{CONSUMER_MIN_GAMES}; a smaller slice is exploration, not a confirmation look "
            "(#38)"
        )
    return problems
