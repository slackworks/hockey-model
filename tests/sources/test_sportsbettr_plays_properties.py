"""Property tests for the parser of the plays that sportsbettr kept (#35)."""

import json
from dataclasses import replace
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from json_mutation import mutations

from hockey_model.sources.nhl_events import parse_event
from hockey_model.sources.shape_errors import SourceParseError, SourceShapeError
from hockey_model.sources.sportsbettr_plays import IMPORT_PARSER, UNKNOWN_STATE, parse_plays

PBP = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "nhl" / "pbp_2025020709.json").read_text()
)
GAME = 2025020709
CODES = {
    PBP["homeTeam"]["id"]: PBP["homeTeam"]["abbrev"],
    PBP["awayTeam"]["id"]: PBP["awayTeam"]["abbrev"],
}
HOME = PBP["homeTeam"]["abbrev"]
NAMED = (SourceParseError, SourceShapeError)
SLOW = settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SLOW
@given(play=st.sampled_from(PBP["plays"]).flatmap(mutations))
def test_a_play_that_parses_with_team_ids_parses_without_them_with_no_owner_or_direction(
    play: object,
) -> None:
    try:
        known = parse_event(play, CODES, HOME)
    except NAMED:
        return
    unknown = parse_event(play, None, None)
    assert replace(known, owner_team=None, attack_x_sign=None) == unknown


@SLOW
@given(payload=mutations({"plays": PBP["plays"]}))
def test_changed_plays_give_rows_with_nothing_invented_or_a_named_error(payload: object) -> None:
    try:
        rows = parse_plays(payload, GAME)
    except NAMED:
        return
    assert rows.events
    assert (rows.home, rows.away, rows.roster) == (None, None, ())
    assert (rows.game_state, rows.parser) == (UNKNOWN_STATE, IMPORT_PARSER)
    assert all(e.owner_team is None and e.attack_x_sign is None for e in rows.events)
