"""Decide which goalie starts a game, and say how sure the answer is."""

import sqlite3
from collections import Counter
from datetime import datetime
from functools import cached_property

from hockey_model.game import (
    Game,
    GoalieStart,
    MissingInput,
    MissingKind,
    StarterSource,
    StarterStatus,
)
from hockey_model.game_model.names import matching_players, name_key
from hockey_model.identity import Catalog
from hockey_model.store.membership import goalie_membership_before
from hockey_model.store.reads import (
    StarterReadRow,
    franchise_codes,
    goalie_starts_before,
    injury_reads_before,
    injury_snapshot_before,
    player_catalog,
    starter_reads_before,
)
from hockey_model.store.source_reads import LIVE_FEED_MAX_AGE
from hockey_model.store.timestamps import iso_utc, parse_iso_utc
from hockey_model.types import HockeyModelError, Player, Slot

# The guess counts starts in this many of the newest games of the team.
STARTER_WINDOW = 10


class _Goalies:
    """The goalies of the store, found by name. The lists are built on first use."""

    def __init__(self, catalog: Catalog, team: str) -> None:
        self.catalog = catalog
        self._team_code = team

    @cached_property
    def league(self) -> list[Player]:
        return [p for p in self.catalog.players if p.eligible == frozenset({Slot.G})]

    @cached_property
    def team(self) -> list[Player]:
        codes = franchise_codes(self._team_code)
        return [p for p in self.league if p.team_code in codes]

    def find(self, name: str | None, *, league: bool = True) -> tuple[Player | None, str, bool]:
        """Return the goalie that ``name`` means, or ``None``, the reason, and ambiguity.

        A goalie that was traded may not have played for the new team yet, so a name
        that matches nobody on the team is looked up in the whole league, unless
        ``league`` is false. Two matches are never resolved by a guess. A read that named no
        goalie matches nobody.
        """
        if name is None:
            return None, "the read names no goalie", False
        if name_key(name) is None:
            return None, f"goalie name {name!r} has no first name or initial and a surname", False
        for pool in (self.team, self.league) if league else (self.team,):
            found = matching_players(name, pool)
            if len(found) == 1:
                return found[0], "", False
            if len(found) > 1:
                return None, f"goalie name {name!r} matches {len(found)} goalies", True
        return None, f"goalie name {name!r} matches no goalie in the store", False


def _unknown(team: str, note: str) -> MissingInput:
    return MissingInput(MissingKind.GOALIE_UNKNOWN, team, note)


def boxscore_starter(
    conn: sqlite3.Connection, game: Game, team: str, catalog: Catalog
) -> GoalieStart | None:
    row = conn.execute(
        "SELECT nhl_id, fetched_at FROM goalie_games WHERE game_id = ? AND team = ?"
        " AND started = 1",
        (game.game_id, team),
    ).fetchone()
    if row is None:
        return None
    return GoalieStart(
        catalog.resolve(row[0]),
        StarterStatus.CONFIRMED,
        StarterSource.NHL_BOXSCORE,
        parse_iso_utc(row[1]),
    )


def _start_from(read: StarterReadRow, player: Player) -> GoalieStart:
    source = StarterSource(read.source)
    return GoalieStart(player, read.status, source, read.fetched_at)


def _first_of_each(seen: list[GoalieStart]) -> list[GoalieStart]:
    """Return the first start of each goalie, in read order.

    Every refresh reads each source again. A note that takes its goalies and times from these
    starts therefore stays the same while the sources say the same thing (#472).
    """
    first: dict[str, GoalieStart] = {}
    for start in seen:
        first.setdefault(start.player.canonical_id, start)
    return list(first.values())


def _said(start: GoalieStart) -> str:
    return f"({start.source}, {iso_utc(start.read_at)})"


def _confirmed_start(seen: list[GoalieStart], team: str) -> tuple[GoalieStart, list[MissingInput]]:
    """Use the first confirmed goalie, with one note for each other confirmed goalie."""
    kept, *others = _first_of_each(seen)
    notes = [
        MissingInput(
            MissingKind.GOALIE_CONFLICT,
            team,
            f"{kept.player.full_name} was confirmed first {_said(kept)} and is used; "
            f"{other.player.full_name} was confirmed later {_said(other)}",
        )
        for other in others
    ]
    return kept, notes


def _likely_start(seen: list[GoalieStart], team: str) -> tuple[GoalieStart, list[MissingInput]]:
    """Use the goalie of the newest likely read, with one note for each other likely goalie."""
    newest = seen[-1]
    used = next(
        start
        for start in _first_of_each(seen)
        if start.player.canonical_id == newest.player.canonical_id
    )
    notes = [
        MissingInput(
            MissingKind.GOALIE_CONFLICT,
            team,
            f"{other.player.full_name} was likely {_said(other)}; "
            f"{used.player.full_name} is likely {_said(used)} and is used",
        )
        for other in _first_of_each(seen)
        if other is not used
    ]
    unconfirmed = f"{used.player.full_name} is likely, not confirmed"
    notes.append(MissingInput(MissingKind.GOALIE_UNCONFIRMED, team, unconfirmed))
    return newest, notes


def _from_reads(
    reads: list[StarterReadRow], goalies: _Goalies, team: str
) -> tuple[GoalieStart | None, list[MissingInput]]:
    """Pick the earliest confirmed read, else the newest likely read.

    A conflict between likely reads shows only when no read is confirmed, because a confirmed
    read decides the start. A read that names no goalie names no starter, so it is skipped.
    """
    # A dict keeps one note for each unmatched name, in the order that the names arrived.
    unmatched: dict[MissingInput, None] = {}
    confirmed: list[GoalieStart] = []
    likely: list[GoalieStart] = []
    for read in reads:
        if read.goalie_name is None or read.status is StarterStatus.UNKNOWN:
            continue
        player, why, _ = goalies.find(read.goalie_name)
        if player is None:
            unmatched[_unknown(team, why)] = None
        elif read.status is StarterStatus.CONFIRMED:
            confirmed.append(_start_from(read, player))
        else:
            likely.append(_start_from(read, player))
    if not confirmed and not likely:
        return None, list(unmatched)
    pick, seen = (_confirmed_start, confirmed) if confirmed else (_likely_start, likely)
    start, notes = pick(seen, team)
    return start, [*unmatched, *notes]


def reported_since(
    conn: sqlite3.Connection, game: Game, team: str, start: GoalieStart, catalog: Catalog
) -> datetime:
    """Return the first read time of the unbroken run of reads that gave ``start``.

    The run holds the reads of the source of ``start`` that name its goalie with its status, up
    to ``start.read_at``. A start with no stored read, such as a boxscore starter, keeps its
    own time.
    """
    goalies = _Goalies(catalog, team)
    since = start.read_at
    reads = starter_reads_before(conn, game.game_id, team, game.start)
    for read in reversed(reads):
        if read.source is not start.source or read.fetched_at > start.read_at:
            continue
        player, _, _ = goalies.find(read.goalie_name)
        same = player is not None and player.canonical_id == start.player.canonical_id
        if not same or read.status is not start.status:
            break
        since = read.fetched_at
    return since


def withdrawn_note(
    conn: sqlite3.Connection,
    team: str,
    start: GoalieStart,
    catalog: Catalog,
    cutoff: tuple[int, datetime],
) -> str | None:
    """Return a note when the newest read of the source of ``start`` no longer gives it.

    The model keeps such a start, because it skips a read with an unknown status. The text holds
    no read time, so a repeated read does not change it.
    """
    game_id, as_of = cutoff
    reads = starter_reads_before(conn, game_id, team, as_of)
    mine = [read for read in reads if read.source is start.source]
    if not mine:
        return None
    newest = mine[-1]
    if newest.goalie_name is None:
        return (
            f"{start.player.full_name} is used as {start.status.value}, and the newest read of "
            f"{start.source.value} names no goalie"
        )
    player, _, _ = _Goalies(catalog, team).find(newest.goalie_name)
    same = player is not None and player.canonical_id == start.player.canonical_id
    if same and newest.status is start.status:
        return None
    return (
        f"{start.player.full_name} is used as {start.status.value}, and the newest read of "
        f"{start.source.value} gives {newest.goalie_name!r} as {newest.status.value}"
    )


def _injured_goalies(
    conn: sqlite3.Connection, goalies: _Goalies, team: str, as_of: datetime
) -> tuple[set[int | None], list[MissingInput]]:
    """Return the ids of the team's goalies who are out, and a note for each unclear name."""
    out: set[int | None] = set()
    notes: list[MissingInput] = []
    snapshot = injury_snapshot_before(conn, as_of)
    if snapshot is not None and as_of - snapshot > LIVE_FEED_MAX_AGE:
        # An old list could still name a goalie who has healed, so no one is left out.
        note = f"the injury list was read at {iso_utc(snapshot)}, which is too old to use"
        notes.append(_unknown(team, note))
    for injury in injury_reads_before(conn, as_of):
        if not injury.is_out or injury.team not in franchise_codes(team):
            continue
        # Only the team's own goalies can be the guessed starter, so an injury name is not
        # looked up in the league: a skater could match goalies of other teams.
        player, why, ambiguous = goalies.find(injury.player_name, league=False)
        if player is not None:
            out.add(player.nhl_id)
        elif ambiguous:
            notes.append(_unknown(team, f"an injured player is unclear: {why}"))
    return out, notes


def _eligible(
    conn: sqlite3.Connection, goalies: _Goalies, team: str, as_of: datetime, ids: set[int]
) -> tuple[set[int], list[MissingInput]]:
    """Return the candidates that have not left the team, and a note for each unclear one.

    Only a guess is filtered. A source that names a goalie may know of a trade that the
    games do not show yet.
    """
    membership = goalie_membership_before(conn, team, ids, as_of)
    notes = [
        _unknown(
            team,
            f"{goalies.catalog.resolve(nhl_id).full_name} has conflicting teams at one start "
            "time; the guess may be wrong",
        )
        for nhl_id in sorted(membership.conflicting)
    ]
    return ids - membership.departed, notes


def _guess(
    conn: sqlite3.Connection, goalies: _Goalies, team: str, as_of: datetime
) -> tuple[GoalieStart | None, list[MissingInput]]:
    starts = goalie_starts_before(conn, team, as_of, STARTER_WINDOW)
    counts = Counter(nhl_id for _, nhl_id in starts)
    out, notes = _injured_goalies(conn, goalies, team, as_of)
    here, member_notes = _eligible(conn, goalies, team, as_of, set(counts) - out)
    order = {nhl_id: rank for rank, (_, nhl_id) in enumerate(reversed(starts))}
    ranked = sorted(here, key=lambda nhl_id: (-counts[nhl_id], -order[nhl_id]))
    notes = [*notes, *member_notes]
    if not ranked:
        why = (
            "every goalie with a recent start is out or has left"
            if counts
            else "the store has no goalie start for the team"
        )
        notes.append(_unknown(team, why))
        return None, notes
    player = goalies.catalog.resolve(ranked[0])
    return GoalieStart(player, StarterStatus.UNKNOWN, StarterSource.MODEL_GUESS, as_of), notes


def _given_goalie(
    game: Game, team: str, given: GoalieStart, as_of: datetime
) -> tuple[GoalieStart, tuple[MissingInput, ...]]:
    """Check a goalie that the caller put on ``game``, as a stored read is checked.

    The read must come before ``min(as_of, game.start)``. The comparison is strict, as in
    ``starter_reads_before``, so a read made at the cutoff is not known yet. The note is the
    one that a stored read of the same status would give.
    """
    cutoff = min(as_of, game.start)
    if given.read_at >= cutoff:
        side = "home" if team == game.home else "away"
        raise HockeyModelError(
            f"the {side} goalie for game {game.game_id} was read at {iso_utc(given.read_at)}, "
            f"which is not before the cutoff {iso_utc(cutoff)}; "
            "give a start that was read before as_of and before the game began"
        )
    name = given.player.full_name
    if given.status is StarterStatus.LIKELY:
        note = f"{name} is likely, not confirmed"
        return given, (MissingInput(MissingKind.GOALIE_UNCONFIRMED, team, note),)
    if given.status is StarterStatus.UNKNOWN:
        return given, (_unknown(team, f"{name} was supplied with an unknown status"),)
    return given, ()


def resolve_goalie(
    conn: sqlite3.Connection,
    game: Game,
    team: str,
    as_of: datetime,
    *,
    use_reads: bool,
    use_boxscore: bool = True,
    catalog: Catalog | None = None,
) -> tuple[GoalieStart | None, tuple[MissingInput, ...]]:
    """Return the goalie for ``team`` in ``game`` at ``as_of``, and what was missing.

    The order is: a goalie on ``game``, which must have been read before the cutoff; the
    boxscore starter when the game has started; the earliest confirmed read; the newest
    likely read; the goalie with the most starts in the last ``STARTER_WINDOW`` games.
    With ``use_reads`` false, only the first two and the last apply.
    With ``use_boxscore`` false, the boxscore of a game that has started is ignored,
    so a backtest can ask what a morning guess would have been.
    A caller that resolves many games passes one ``catalog`` to reuse.
    """
    given = game.home_goalie if team == game.home else game.away_goalie
    if given is not None:
        return _given_goalie(game, team, given, as_of)
    catalog = player_catalog(conn) if catalog is None else catalog
    if use_boxscore and as_of >= game.start:
        started = boxscore_starter(conn, game, team, catalog)
        if started is not None:
            note = "prediction made after puck drop; the goalie is the boxscore starter"
            return started, (MissingInput(MissingKind.LATE_RUN, team, note),)
    goalies = _Goalies(catalog, team)
    notes: list[MissingInput] = []
    reads: list[StarterReadRow] = []
    if use_reads:
        reads = starter_reads_before(conn, game.game_id, team, as_of)
        chosen, notes = _from_reads(reads, goalies, team)
        if chosen is not None:
            return chosen, tuple(notes)
    guessed, guess_notes = _guess(conn, goalies, team, as_of)
    notes = [*notes, *guess_notes]
    if guessed is None:
        return None, tuple(notes)
    why = "no source names the starter; the goalie with the most recent starts is used"
    if any(read.goalie_name is not None for read in reads):
        why = (
            "no source names a starter that this code can use; "
            "the goalie with the most recent starts is used"
        )
    return guessed, (*notes, _unknown(team, why))
