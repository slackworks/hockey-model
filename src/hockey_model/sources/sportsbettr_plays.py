"""Read the plays that a sportsbettr store kept for one game (#35). This module parses only.

sportsbettr keeps each play object of the NHL play-by-play feed, with the id of the owner team of
the play, and it keeps nothing else of the feed: no map from a team id to a team, no home team,
no roster, no game state. The parsed rows therefore have no owner team, no attack direction, and
no roster, and the game state is ``UNKNOWN``. The archive keeps the raw ids, so a later version of
the parser can map them from the schedule of the store. A later step does not guess these
values. A native read of the feed replaces them.
Design: docs/design/pbp-shift-dataset.md
"""

from hockey_model.sources.nhl_events import PbpRows, check_unique, parse_event
from hockey_model.sources.payload import as_list, as_mapping, field
from hockey_model.sources.shape_errors import SourceParseError

SOURCE = "sportsbettr_plays"
# Change the version when a parser change can change a parsed row.
IMPORT_PARSER = "sportsbettr_plays:1"
UNKNOWN_STATE = "UNKNOWN"


def parse_plays(payload: object, game_id: int) -> PbpRows:
    """Return the events of the imported plays of game ``game_id``.

    The payload is ``{"plays": [...]}``. Raises ``SourceParseError`` for a missing list, an
    empty list, a mistyped field, and a repeated event id.
    """
    where = f"imported plays {game_id}"
    top = as_mapping(SOURCE, payload, where)
    plays = as_list(SOURCE, field(SOURCE, top, "plays", where), f"{where} plays")
    if not plays:
        raise SourceParseError(SOURCE, f"{where} lists no play")
    events = tuple(parse_event(raw, None, None) for raw in plays)
    check_unique(events, where)
    return PbpRows(game_id, None, None, UNKNOWN_STATE, (), events, IMPORT_PARSER)
