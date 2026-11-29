"""Join an ESPN skater to the roster of a game by name (#35).

The ESPN table keeps the athlete id and a name, and no NHL id. The reconciliation joins them to
the roster of the game when it reads, so a rebuild of a summary never depends on the player
catalog of the day. The writer stores the team of an ESPN skater as an NHL team code, so a row
joins only the roster of the team that its label names, and only when that team played the game.
A name joins when it is the only one that it names on that team: an exact name, or an initial
and a surname. A name that is absent, ambiguous, or already joined by another ESPN row stays
unjoined, and the caller reports it.
Design: docs/design/pbp-shift-dataset.md
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence

from hockey_model.game_model.names import name_key, plain_name

_NO_TEAM = "no team of the store names the ESPN team"
_NO_SKATER = "no single skater of the team has the name"
_JOINED = "another ESPN skater of the summary already names this skater"


def _skater(name: str, rows: Sequence[tuple[int, str]]) -> int | None:
    """Return the one skater of ``rows`` that ``name`` names, or None for none and for more."""
    plain = plain_name(name)
    exact = [nhl_id for nhl_id, row_name in rows if plain_name(row_name) == plain]
    if len(exact) == 1:
        return exact[0]
    want = name_key(name)
    if want is None:
        return None
    keyed = [nhl_id for nhl_id, row_name in rows if name_key(row_name) == want]
    return keyed[0] if len(keyed) == 1 else None


def _entry(espn_id: int, name: str, team: str, reason: str) -> dict[str, object]:
    return {"espn_id": espn_id, "name": name, "team": team, "reason": reason}


def join_skaters(
    espn_rows: Sequence[tuple[int, str, str]],
    roster: Iterable[tuple[int, str, str]],
    teams: tuple[str, str],
) -> tuple[dict[int, int], list[dict[str, object]]]:
    """Return the NHL id of each ESPN skater, and one entry for each skater that does not join.

    ``espn_rows`` holds ``(espn_id, espn_name, team)``. ``roster`` holds ``(nhl_id,
    full_name, team)`` of the skaters of the game, from its play-by-play. ``teams`` holds the
    home and away team codes, so a name never joins a team that did not play.
    """
    playing = set(teams)
    by_team: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for nhl_id, name, team in roster:
        by_team[team].append((nhl_id, name))
    join: dict[int, int] = {}
    taken: set[int] = set()
    unjoined: list[dict[str, object]] = []
    for espn_id, name, team in espn_rows:
        if team not in playing:
            unjoined.append(_entry(espn_id, name, team, _NO_TEAM))
            continue
        found = _skater(name, by_team.get(team, []))
        if found is None:
            unjoined.append(_entry(espn_id, name, team, _NO_SKATER))
        elif found in taken:
            unjoined.append(_entry(espn_id, name, team, _JOINED))
        else:
            join[espn_id] = found
            taken.add(found)
    return join, unjoined
