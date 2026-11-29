"""Join an ESPN skater to the roster of a game by name (#35).

The ESPN table keeps the athlete id and a name, and no NHL id. The reconciliation joins them to
the roster of the game when it reads, so a rebuild of a summary never depends on the player
catalog of the day. ESPN also writes a team label that is not an NHL team code, so the join
finds the team of the store that each label names before it matches any name. A name joins when
it is the only one that it names on that team: an exact full name, or an initial and a surname.
A name that is absent or ambiguous stays unjoined, and the caller reports it.
Design: docs/design/pbp-shift-dataset.md
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence

from hockey_model.game_model.names import name_key

_NO_TEAM = "no team of the store names the ESPN team"
_NO_SKATER = "no single skater of the team has the name"


def _same(left: str, right: str) -> bool:
    """Return True when the two names name the same skater: an exact name or one name key."""
    if left.casefold() == right.casefold():
        return True
    want = name_key(left)
    return want is not None and name_key(right) == want


def _votes(
    espn_rows: Sequence[tuple[int, str, str]], by_team: Mapping[str, list[tuple[int, str]]]
) -> Counter[tuple[str, str]]:
    """Count the names of each ESPN team label that only one team of the store holds."""
    votes: Counter[tuple[str, str]] = Counter()
    for _, name, label in espn_rows:
        teams = [
            team
            for team, rows in by_team.items()
            if any(_same(row_name, name) for _, row_name in rows)
        ]
        if len(teams) == 1:
            votes[(label, teams[0])] += 1
    return votes


def _mapping(votes: Counter[tuple[str, str]], teams: Iterable[str]) -> dict[str, str]:
    """Return the team of the store that each ESPN team label names.

    The label that most of its exact names agree on wins. A label whose best team ties with a
    second team names neither, because a wrong team gives a wrong check with no error.
    """
    want = set(teams)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for (label, team), count in votes.items():
        if team in want:
            counts[label][team] += count
    found: dict[str, str] = {}
    for label, per_team in counts.items():
        ranked = per_team.most_common(2)
        if len(ranked) == 2 and ranked[0][1] == ranked[1][1]:  # noqa: PLR2004
            continue
        found[label] = ranked[0][0]
    return found


def _skater(name: str, rows: Sequence[tuple[int, str]]) -> int | None:
    """Return the one skater of ``rows`` that ``name`` names, or None for none and for more."""
    exact = [nhl_id for nhl_id, row_name in rows if row_name.casefold() == name.casefold()]
    if len(exact) == 1:
        return exact[0]
    want = name_key(name)
    if want is None:
        return None
    keyed = [nhl_id for nhl_id, row_name in rows if name_key(row_name) == want]
    return keyed[0] if len(keyed) == 1 else None


def join_skaters(
    espn_rows: Sequence[tuple[int, str, str]],
    roster: Iterable[tuple[int, str, str]],
    teams: tuple[str, str],
) -> tuple[dict[int, int], list[dict[str, object]]]:
    """Return the NHL id of each ESPN skater, and one entry for each skater that does not join.

    ``espn_rows`` holds ``(espn_id, espn_name, team_label)``. ``roster`` holds ``(nhl_id,
    full_name, team)`` of the skaters of the game, from its play-by-play. ``teams`` holds the
    home and away team codes, so a name never joins a team that did not play.
    """
    by_team: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for nhl_id, name, team in roster:
        by_team[team].append((nhl_id, name))
    labels = _mapping(_votes(espn_rows, by_team), teams)
    join: dict[int, int] = {}
    unjoined: list[dict[str, object]] = []
    for espn_id, name, label in espn_rows:
        team = labels.get(label)
        found = None if team is None else _skater(name, by_team.get(team, []))
        if found is None:
            reason = _NO_TEAM if team is None else _NO_SKATER
            unjoined.append({"espn_id": espn_id, "name": name, "team": label, "reason": reason})
        else:
            join[espn_id] = found
    return join, unjoined
