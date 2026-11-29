"""Shared helpers for the experiment checker tests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from seeding import add_game, add_goalie, add_goalie_form, add_team_form

from hockey_model.backtest.metrics import MIN_BLOCK_LENGTH, MIN_INDEPENDENT_BLOCKS
from hockey_model.experiments.models import CONSUMER, ExperimentRecord
from hockey_model.experiments.spend import CONSUMER_MIN_GAMES, text_sha256

VALID_RECORD_DATA = {
    "id": "0001-valid",
    "title": "Valid record",
    "hypothesis": "Feature X improves log loss.",
    "cohort": "confirmation",
    "data_cutoff": "2026-10-31",
    "primary_metric": "mean_per_game_log_loss",
    "baseline": {"fit_id": 1, "commit": "abc123"},
    "selection_folds": [[20152016, 20212022]],
    "min_games": 10,
    "candidate_features": ["xg_form", "rest"],
    "look_number": 1,
    "expected_effect": None,
    "promotion_criterion": "95th percentile below zero",
    "failure_outcome": "ship Elo alone",
    "status": "registered",
}

# Seasons a confirmation run needs: selection seasons, validation seasons, and
# seasons to fit on before the scored cohort.
FIT_SEASONS = range(20152016, 20262027, 10001)

CONSUMER_PROTOCOL = "phaedrus1992/sportsbettr@0d0d0d0 docs/design/2026-27-nhl-confirmation.md"
CONSUMER_VERSION = "0123456789abcdef"
CONSUMER_ISSUE = "https://github.com/phaedrus1992/sportsbettr/issues/1420"
CONSUMER_LINK = "https://github.com/phaedrus1992/sportsbettr/issues/1420#issuecomment-1"


def manifest_of(
    games: int,
    start: datetime | None = None,
    per_day: int = 8,
    training_cutoff: datetime | None = None,
) -> str:
    """Return a manifest of ``games`` lines, ``per_day`` games a day from ``start``.

    ``start`` defaults to 2026-10-02. A consumer look scores the games that the model did not
    train on, and a cutoff day runs to about 04:00Z the next morning, so ``training_cutoff``
    fills the manifest from the start of the second day after it. Eight games a day is a full
    slate, so 1,000 games cover about four months.
    """
    first = start or training_cutoff or datetime(2026, 10, 2, tzinfo=UTC)
    if training_cutoff is not None:
        first = max(first, training_cutoff + timedelta(days=2))
    return "".join(
        f"{CONSUMER_VERSION} {2026020000 + index} "
        f"{(first + timedelta(days=(index - 1) // per_day)):%Y-%m-%dT%H:%M:%SZ}\n"
        for index in range(1, games + 1)
    )


def manifest_ending(games: int, last: datetime, first: datetime) -> str:
    """Return ``games`` lines spread from ``first`` through ``last``, ending on ``last``.

    A test that needs a known floor over a short window needs both ends exact, and a fixed
    games-a-day rate cannot give that for 1,000 games.
    """
    span = (last - first).days
    lines = []
    for index in range(1, games + 1):
        day = min(round((index - 1) * span / (games - 1)), span)
        start = f"{first + timedelta(days=day):%Y-%m-%dT%H:%M:%SZ}"
        lines.append(f"{CONSUMER_VERSION} {2026020000 + index} {start}\n")
    return "".join(lines)


# A consumer look needs 1,000 games (#38), so the shared fixture names that many.
CONSUMER_MANIFEST = manifest_of(CONSUMER_MIN_GAMES)

VALID_CONSUMER_OBJECT = {
    "repository": "phaedrus1992/sportsbettr",
    "issue": CONSUMER_ISSUE,
    "protocol": CONSUMER_PROTOCOL,
    "protocol_sha256": text_sha256(CONSUMER_PROTOCOL),
    "game_manifest": CONSUMER_MANIFEST,
    "game_manifest_sha256": text_sha256(CONSUMER_MANIFEST),
}

VALID_CONSUMER_DATA = {
    "id": "0004-sportsbettr-look",
    "title": "sportsbettr confirmation look on 2026-27",
    "hypothesis": "The forecast adds value to the closing price.",
    "cohort": CONSUMER,
    # The training cutoff sits before the first game the manifest scores.
    "data_cutoff": "2026-09-30",
    "consumer": VALID_CONSUMER_OBJECT,
    "model_version": CONSUMER_VERSION,
    "status": "registered",
    "result": None,
}

# The scored cohort of a run needs this many games for a bootstrap interval.
ENOUGH_GAMES = MIN_INDEPENDENT_BLOCKS * MIN_BLOCK_LENGTH


def make_record(data: dict | None = None) -> ExperimentRecord:
    """Create a valid record from base data, overridden by data."""
    merged = {**VALID_RECORD_DATA, **(data or {})}
    return ExperimentRecord.from_dict(merged)


def make_consumer_record(**changes: object) -> ExperimentRecord:
    """Create a valid consumer record, with ``changes`` applied to the base data.

    The protocol and the manifest carry the hash of their own text, so the record passes the
    check until a test changes one without the other. A ``data_cutoff`` that ``changes`` names
    moves the manifest past that cutoff, because the manifest scores games the model did not
    train on.
    """
    merged = {**VALID_CONSUMER_DATA, **changes}
    cutoff = merged.get("data_cutoff", VALID_CONSUMER_DATA["data_cutoff"])
    if "consumer" not in changes and str(cutoff) != VALID_CONSUMER_DATA["data_cutoff"]:
        manifest = manifest_of(
            CONSUMER_MIN_GAMES,
            training_cutoff=datetime.fromisoformat(str(cutoff)).replace(tzinfo=UTC),
        )
        merged["consumer"] = consumer_object(
            game_manifest=manifest, game_manifest_sha256=text_sha256(manifest)
        )
    return ExperimentRecord.from_dict(merged)


def consumer_object(**changes: object) -> dict:
    """Return the consumer object of a valid consumer record, with ``changes`` applied."""
    return {**VALID_CONSUMER_OBJECT, **changes}


def register(registry: Path, data: dict | None = None) -> ExperimentRecord:
    """Write a record into the fixture registry and return it."""
    record = make_record(data)
    record.save(registry / f"{record.id}.json")
    return record


def seed(store, seasons, *, game_type: int = 2, first_id: int = 1, games: int = 20) -> int:
    """Put ``games`` final games in each season and return the last game id used."""
    game_id = first_id - 1
    for season in seasons:
        for index in range(games):
            game_id += 1
            start = datetime(season // 10000, 11, 2) + timedelta(
                days=index % 20, minutes=(index // 20) * 90
            )
            add_game(
                store, game_id, start.strftime("%Y-%m-%dT%H:%M"), season=season, game_type=game_type
            )
            # Form and a starter for both teams, so the features are measured, not imputed.
            add_team_form(store, game_id, "TOR", 2.6, 2.5)
            add_team_form(store, game_id, "BOS", 2.5, 2.6)
            add_goalie(store, game_id, "TOR", 11, "G TOR")
            add_goalie(store, game_id, "BOS", 21, "G BOS")
            add_goalie_form(store, game_id, 11, 2.5, 2)
            add_goalie_form(store, game_id, 21, 2.5, 2)
    return game_id
