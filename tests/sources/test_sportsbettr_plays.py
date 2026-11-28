"""Tests for the parser of the plays that a sportsbettr store kept (#35)."""

import json
from pathlib import Path

import pytest

from hockey_model.sources.shape_errors import SourceParseError
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER, UNKNOWN_STATE, parse_plays

FIXTURE = Path(__file__).parent.parent / "fixtures" / "nhl" / "pbp_2025020709.json"
GAME = 2025020709


def _plays() -> list[dict]:
    return json.loads(FIXTURE.read_text())["plays"]


def test_the_parser_names_its_version_apart_from_the_feed_parser() -> None:
    assert IMPORT_PARSER.startswith("sportsbettr_plays:")


def test_the_plays_of_a_game_give_events_with_no_team_and_no_roster() -> None:
    rows = parse_plays({"plays": _plays()}, GAME)
    assert len(rows.events) == len(_plays())
    assert (rows.home, rows.away, rows.roster, rows.game_state) == (None, None, (), UNKNOWN_STATE)
    assert {e.owner_team for e in rows.events} == {None}
    assert {e.attack_x_sign for e in rows.events} == {None}


def test_the_clock_and_the_players_of_a_play_still_parse() -> None:
    rows = parse_plays({"plays": _plays()}, GAME)
    goal = next(e for e in rows.events if e.type == "goal")
    assert goal.players[0] is not None
    assert goal.game_second is not None


@pytest.mark.parametrize("payload", [[], {}, {"plays": None}, {"plays": "x"}, {"plays": []}])
def test_a_payload_without_a_list_of_plays_is_a_named_error(payload: object) -> None:
    with pytest.raises(SourceParseError, match="imported plays 2025020709"):
        parse_plays(payload, GAME)


def test_a_repeated_event_id_is_a_named_error() -> None:
    plays = _plays()
    plays.append(plays[0])
    with pytest.raises(SourceParseError, match="lists event .* twice"):
        parse_plays({"plays": plays}, GAME)


def test_a_play_with_no_period_is_a_named_error() -> None:
    plays = _plays()
    del plays[3]["periodDescriptor"]
    with pytest.raises(SourceParseError, match="periodDescriptor"):
        parse_plays({"plays": plays}, GAME)
