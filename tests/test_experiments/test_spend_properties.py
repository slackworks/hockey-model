"""Property tests for the spend module: the cutoff floor, the hashes, and the consumer checks.

Each test states the rule that the production code promises, over generated records rather
than over a fixed list, so a branch that the examples miss fails here.
"""

import re
from datetime import date

from experiment_support import (
    CONSUMER_MANIFEST,
    CONSUMER_VERSION,
    consumer_object,
    make_consumer_record,
    make_record,
)
from hypothesis import given
from hypothesis import strategies as st

from hockey_model.experiments.kind import kind_problems
from hockey_model.experiments.models import (
    SPENDING_COHORTS,
    STATUS_WITHDRAWN,
    ExperimentRecord,
)
from hockey_model.experiments.schemas import MANIFEST_LINE_PATTERN, SHA256_PATTERN
from hockey_model.experiments.spend import (
    cutoff_instant,
    latest_data_cutoff,
    spent_floor,
    text_sha256,
)

_DAYS = st.dates(min_value=date(2015, 1, 1), max_value=date(2035, 12, 31))
_STATUSES = st.sampled_from(["registered", "withdrawn", "promoted", "rejected"])
_GAMES_RESULT = {
    "games": 20,
    "difference": 0.0,
    "interval": [0.0, 0.001],
    "csv_path": "experiments/results/x.csv",
    "csv_hash": "a" * 64,
}
_RESULTS = {
    "registered": None,
    "withdrawn": None,
    "promoted": _GAMES_RESULT,
    "rejected": _GAMES_RESULT,
}


@st.composite
def _registry(draw) -> list[ExperimentRecord]:
    """Draw a registry of confirmation and consumer records with mixed statuses."""
    records: list[ExperimentRecord] = []
    for index in range(draw(st.integers(min_value=0, max_value=4))):
        day = draw(_DAYS).isoformat()
        status = draw(_STATUSES)
        if draw(st.booleans()):
            records.append(
                make_consumer_record(id=f"{index:04d}-consumer", data_cutoff=day, status=status)
            )
        else:
            records.append(
                make_record(
                    {
                        "id": f"{index:04d}-confirm",
                        "data_cutoff": day,
                        "look_number": 1,
                        "status": status,
                        "result": _RESULTS[status],
                    }
                )
            )
    return records


class TestLatestDataCutoff:
    """The floor is the latest cutoff among the records that spend games."""

    @given(_registry())
    def test_the_floor_is_the_maximum_over_the_spending_records(
        self, records: list[ExperimentRecord]
    ) -> None:
        spent = [
            record
            for record in records
            if record.cohort in SPENDING_COHORTS and record.status != STATUS_WITHDRAWN
        ]
        assert latest_data_cutoff(records) == max(
            (cutoff_instant(record) for record in spent), default=None
        )

    @given(_registry())
    def test_a_withdrawn_or_exploration_record_never_raises_the_floor(
        self, records: list[ExperimentRecord]
    ) -> None:
        kept = [
            record
            for record in records
            if record.status != STATUS_WITHDRAWN and record.cohort in SPENDING_COHORTS
        ]
        assert latest_data_cutoff(records) == latest_data_cutoff(kept)


class TestSpentFloor:
    """The floor of one record reads every other record and never the record itself."""

    @given(_registry())
    def test_the_floor_ignores_the_named_record(self, records: list[ExperimentRecord]) -> None:
        if not records:
            return
        record_id = records[0].id
        others = [record for record in records if record.id != record_id]
        assert spent_floor(records, record_id) == latest_data_cutoff(others)


class TestKindProblems:
    """A valid record of either kind passes, and every field of the other kind is named."""

    @given(day=_DAYS)
    def test_a_valid_consumer_record_has_no_problem(self, day: date) -> None:
        record = make_consumer_record(data_cutoff=day.isoformat())
        assert kind_problems(record) == []

    @given(day=_DAYS, status=_STATUSES)
    def test_a_valid_confirmation_record_has_no_problem(self, day: date, status: str) -> None:
        record = make_record(
            {"data_cutoff": day.isoformat(), "status": status, "result": _RESULTS[status]}
        )
        assert kind_problems(record) == []

    @given(
        day=_DAYS,
        fields=st.sets(
            st.sampled_from(["consumer", "model_version"]),
            min_size=1,
            max_size=2,
        ),
    )
    def test_a_confirmation_record_names_every_consumer_field(
        self, day: date, fields: set[str]
    ) -> None:
        data = {
            "consumer": {
                "repository": "phaedrus1992/sportsbettr",
                "issue": "https://github.com/phaedrus1992/sportsbettr/issues/1420",
                "protocol": "p",
                "protocol_sha256": text_sha256("p"),
                "game_manifest": "0123456789abcdef 1 2026-10-01T00:00:00Z\n",
                "game_manifest_sha256": text_sha256("0123456789abcdef 1 2026-10-01T00:00:00Z\n"),
            },
            "model_version": "0123456789abcdef",
        }
        record = make_record(
            {"data_cutoff": day.isoformat(), **{name: data[name] for name in fields}}
        )
        problems = kind_problems(record)
        assert all(any(name in problem for problem in problems) for name in fields)


class TestTextSha256:
    """The digest has one shape, and it changes when the text changes."""

    @given(st.text(max_size=200))
    def test_the_digest_has_the_sha256_shape(self, text: str) -> None:
        assert re.fullmatch(SHA256_PATTERN, text_sha256(text))

    @given(st.text(max_size=200), st.text(min_size=1, max_size=4))
    def test_a_changed_text_gives_a_different_digest(self, text: str, suffix: str) -> None:
        assert text_sha256(text) != text_sha256(text + suffix)


class TestConsumerHashes:
    """A consumer object that carries the hash of its own text has no hash problem."""

    @given(st.text(max_size=200), st.text(max_size=200))
    def test_the_true_hash_of_each_text_passes(self, protocol: str, manifest: str) -> None:
        record = make_consumer_record(
            consumer=consumer_object(
                protocol=protocol,
                protocol_sha256=text_sha256(protocol),
                game_manifest=manifest,
                game_manifest_sha256=text_sha256(manifest),
            )
        )
        problems = [problem for problem in kind_problems(record) if "sha256" in problem]
        assert problems == []

    @given(st.text(max_size=200), st.text(min_size=1, max_size=4))
    def test_a_changed_protocol_with_the_old_hash_is_reported(
        self, protocol: str, suffix: str
    ) -> None:
        record = make_consumer_record(
            consumer=consumer_object(
                protocol=protocol + suffix, protocol_sha256=text_sha256(protocol)
            )
        )
        assert any("protocol_sha256" in problem for problem in kind_problems(record))


class TestManifestLine:
    """A manifest line matches the pattern when every field has a valid shape."""

    @given(
        st.text(alphabet="0123456789abcdef", min_size=16, max_size=16),
        st.integers(min_value=1, max_value=9_999_999_999),
    )
    def test_a_line_built_from_valid_parts_matches(self, version: str, game_id: int) -> None:
        assert re.fullmatch(MANIFEST_LINE_PATTERN, f"{version} {game_id} 2026-10-01T00:00:00Z")

    @given(st.text(alphabet="0123456789abcdef", min_size=15, max_size=15))
    def test_a_line_with_a_short_version_does_not_match(self, version: str) -> None:
        assert re.fullmatch(MANIFEST_LINE_PATTERN, f"{version} 1 2026-10-01T00:00:00Z") is None

    @given(st.text(alphabet="0123456789", min_size=11, max_size=12))
    def test_a_line_with_an_overlong_game_id_does_not_match(self, game_id: str) -> None:
        line = f"{CONSUMER_VERSION} {game_id} 2026-10-01T00:00:00Z"
        assert re.fullmatch(MANIFEST_LINE_PATTERN, line) is None


class TestTheManifestMeansWhatItSays:
    """A shaped line with an impossible date or clock time fails the check."""

    @given(st.sampled_from(["2026-13-01", "2026-01-32", "2026-00-10"]))
    def test_an_impossible_date_is_reported(self, day: str) -> None:
        assert _manifest_report(f"{CONSUMER_VERSION} 1 {day}T00:00:00Z")

    @given(st.sampled_from(["24:00:00", "23:60:00", "23:59:60"]))
    def test_an_impossible_clock_time_is_reported(self, clock: str) -> None:
        assert _manifest_report(f"{CONSUMER_VERSION} 1 2026-10-01T{clock}Z")


def _manifest_report(line: str) -> str:
    """Return the manifest problem that the line raises, or an empty string."""
    record = make_consumer_record(
        consumer=consumer_object(game_manifest=line, game_manifest_sha256=text_sha256(line))
    )
    return next(
        (problem for problem in kind_problems(record) if "game_manifest" in problem),
        "",
    )


def test_the_default_manifest_passes_the_check() -> None:
    """The shared consumer fixture is valid, so a property test that breaks it starts clean."""
    assert kind_problems(make_consumer_record()) == []
    assert CONSUMER_MANIFEST.startswith(CONSUMER_VERSION)
