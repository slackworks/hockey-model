"""Read Daily Faceoff starting goalies. This module fetches and parses; it stores nothing.

Daily Faceoff has no API. The page holds its data as JSON in a ``__NEXT_DATA__`` script.
"""

import re
from collections.abc import Mapping

from hockey_model.game import StarterSource, StarterStatus
from hockey_model.sources.http import HttpClient
from hockey_model.sources.payload import as_list, as_mapping, field, get_json_text, utc_field
from hockey_model.sources.shape_errors import SourceParseError
from hockey_model.sources.starters import StarterRead
from hockey_model.sources.teams import from_daily_faceoff

SOURCE = "daily_faceoff"
STARTERS_URL = "https://www.dailyfaceoff.com/starting-goalies"
# The parser name that an archived payload records. Change the version when a parser change can
# change a parsed row. The parser took version 2 with the unnamed-status handling (#325).
PARSER = "daily_faceoff:3"
_NEXT_DATA = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
# A goalie that the page names without a strength is the page's projection only.
_STATUS_MAP = {
    None: StarterStatus.UNKNOWN,
    "Likely": StarterStatus.LIKELY,
    "Confirmed": StarterStatus.CONFIRMED,
}
_SIDES = ("home", "away")


def _page_games(html: str) -> list[object]:
    match = _NEXT_DATA.search(html)
    if match is None:
        raise SourceParseError(SOURCE, "the page has no __NEXT_DATA__ script; the page changed")
    top = as_mapping(
        SOURCE, get_json_text(SOURCE, match.group(1), "__NEXT_DATA__"), "__NEXT_DATA__"
    )
    props = as_mapping(SOURCE, field(SOURCE, top, "props", "__NEXT_DATA__"), "props")
    page = as_mapping(SOURCE, field(SOURCE, props, "pageProps", "props"), "pageProps")
    return as_list(SOURCE, field(SOURCE, page, "data", "pageProps"), "pageProps data")


def _side_read(game: Mapping[str, object], side: str, where: str, notes: list[str]) -> StarterRead:
    """Return the read of one side, and a note when its status is one that this code does not name.

    A status that this code does not name becomes ``UNKNOWN`` and adds a note, so one new label
    never fails the whole page read (#325). The read is kept and stored, and the model skips it,
    because an unnamed label is not a confidence that this code can act on.

    A null name is a read that worked and named no goalie. It keeps the null name, so the model
    can tell a page that dropped the goalie apart from a page that nobody read (#475). A page
    that names no goalie gives no confidence, so such a read is ``UNKNOWN`` whatever the label.
    """
    name = field(SOURCE, game, f"{side}GoalieName", where)
    label = field(SOURCE, game, f"{side}NewsStrengthName", where)
    if name is not None and (not isinstance(name, str) or not name):
        raise SourceParseError(SOURCE, f"{where} {side}GoalieName must be a string, got {name!r}")
    status = _STATUS_MAP.get(label) if label is None or isinstance(label, str) else None
    if status is None:
        who = name if isinstance(name, str) else f"the {side} goalie"
        notes.append(f"{SOURCE} starters: {who} ({where}) has status {label!r}, which is not named")
    abbrev = field(SOURCE, game, f"{side}TeamAbbreviation", where)
    if not isinstance(abbrev, str):
        raise SourceParseError(SOURCE, f"{where} {side}TeamAbbreviation must be a string")
    return StarterRead(
        utc_field(SOURCE, game, "dateGmt", where),
        from_daily_faceoff(abbrev),
        name,
        StarterStatus.UNKNOWN if name is None or status is None else status,
        StarterSource.DAILY_FACEOFF,
    )


def parse_starters(html: str, notes: list[str] | None = None) -> list[StarterRead]:
    """Return the starting goalie reads of the page, one for each side of each game.

    A side that names no goalie gives a read with a null name.

    ``notes`` collects one line for each status that this code does not name, so the caller
    can report it. A status never stops the read (#325).
    """
    reads: list[StarterRead] = []
    found: list[str] = []
    for raw in _page_games(html):
        game = as_mapping(SOURCE, raw, "a page game")
        where = f"game at {game.get('dateGmt', '?')}"
        for side in _SIDES:
            reads.append(_side_read(game, side, where, found))
    if notes is not None:
        # The read succeeded, so a note never hides a failure. It only names an unknown status.
        notes.extend(found)
    return reads


def fetch_starters(client: HttpClient, notes: list[str] | None = None) -> list[StarterRead]:
    """Fetch the Daily Faceoff starting goalies page and parse it.

    ``notes`` collects one line for each status that this code does not name, so the caller
    can report it. A status never stops the read (#325).
    """
    try:
        html = client.get(SOURCE, STARTERS_URL).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceParseError(SOURCE, f"{STARTERS_URL} is not UTF-8 text: {exc}") from exc
    return parse_starters(html, notes)
