"""Reconciliation checks 3 and 4: the shift time against the boxscore and against ESPN (#35).

Check 3 compares the merged shift time of each skater with the time on ice of the boxscore.
Check 4 compares the time on ice by strength, and the merged shift count, with the ESPN skaters
of the sample. A name does not join the two sources here: the store joins an ESPN skater to the
roster of the game before it calls these functions.
Design: docs/design/pbp-shift-dataset.md
"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from hockey_model.reconcile import MAX_LISTED, CheckResult
from hockey_model.stints import Interval, Stint, merge_intervals

# The difference in seconds that each check allows: the 99th percentile of the measured rows,
# rounded up to 5 seconds. The real backfill measured both values on every season:
# docs/research/2026-12-01-pbp-shift-coverage.md.
TOI_TOLERANCE_S = 5
STRENGTH_TOI_TOLERANCE_S = 70

# The shift chart of the NHL feed writes a short window beside a period end, and ESPN counts that
# window as part of the shift next to it. The count of the stints is therefore off by one on a
# skater with such a window.
SHIFT_COUNT_TOLERANCE = 1

EVEN_STRENGTH = "ES"
POWER_PLAY = "PP"
SHORT_HANDED = "SH"


@dataclass(frozen=True, slots=True)
class SkaterToi:
    """The merged shift time of one skater, and the time on ice of the boxscore line."""

    player: int
    shift_seconds: int
    boxscore_seconds: int


@dataclass(frozen=True, slots=True)
class EspnStrength:
    """The time on ice by strength of one ESPN skater, and the shift count of the summary."""

    player: int
    toi: int
    pp_toi: int
    sh_toi: int
    es_toi: int
    shifts: int


@dataclass(frozen=True, slots=True)
class StintStrength:
    """The time on ice by strength of one skater in the stints, and its merged shift count."""

    player: int
    pp_seconds: int
    sh_seconds: int
    es_seconds: int
    shifts: int


def _result(
    name: str, differing: Sequence[Mapping[str, object]], tolerance_s: int, checked: int
) -> CheckResult:
    """Return the result of a check: a pass when it found no difference, else the listed ones."""
    detail: dict[str, object] = {"tolerance": tolerance_s, "checked": checked}
    if differing:
        detail["total"] = len(differing)
        detail["skaters"] = list(differing)[:MAX_LISTED]
        return CheckResult(name, False, detail)
    return CheckResult(name, True, detail)


def check_shift_toi(
    skaters: Sequence[SkaterToi], tolerance_s: int = TOI_TOLERANCE_S
) -> CheckResult:
    """Each skater's merged shift time is within ``tolerance_s`` of the boxscore time on ice.

    The check fails when it read no skater. A shift chart that names no player of a boxscore
    line arrives here with no shift time, so it is a difference unless that time is within the
    tolerance of zero.
    """
    if not skaters:
        return CheckResult("shift_toi", False, {"reason": "no skater to check"})
    differing = [
        {
            "player": s.player,
            "shifts": s.shift_seconds,
            "boxscore": s.boxscore_seconds,
            "difference": s.shift_seconds - s.boxscore_seconds,
        }
        for s in skaters
        if abs(s.shift_seconds - s.boxscore_seconds) > tolerance_s
    ]
    return _result("shift_toi", differing, tolerance_s, len(skaters))


def strength_triples(row: EspnStrength, mine: StintStrength) -> Iterator[tuple[str, int, int]]:
    """Yield the strength, the ESPN seconds, and the stint seconds of each strength."""
    yield EVEN_STRENGTH, row.es_toi, mine.es_seconds
    yield POWER_PLAY, row.pp_toi, mine.pp_seconds
    yield SHORT_HANDED, row.sh_toi, mine.sh_seconds


def _strength_failures(row: EspnStrength, mine: StintStrength, tolerance_s: int) -> list[dict]:
    """Return one entry for each strength, and for the shift count, that differs."""
    found: list[dict] = []
    for strength, theirs, ours in strength_triples(row, mine):
        if abs(ours - theirs) > tolerance_s:
            found.append(
                {"player": row.player, "strength": strength, "stints": ours, "espn": theirs}
            )
    if abs(mine.shifts - row.shifts) > SHIFT_COUNT_TOLERANCE:
        found.append(
            {"player": row.player, "reason": "shifts", "stints": mine.shifts, "espn": row.shifts}
        )
    return found


def check_strength_toi(
    espn: Sequence[EspnStrength],
    stints: Mapping[int, StintStrength],
    tolerance_s: int = STRENGTH_TOI_TOLERANCE_S,
    unjoined: Sequence[Mapping[str, object]] = (),
) -> CheckResult:
    """The stints give the ESPN time on ice by strength, and the merged shift count, of a game.

    The shift count is within ``SHIFT_COUNT_TOLERANCE`` of the count of the summary. The check
    fails when it read no ESPN skater, when an ESPN skater did not join the roster, and when an
    ESPN skater that played has no shift. A skater with no time on ice and no shift is not a
    difference.
    """
    if not espn and not unjoined:
        return CheckResult("strength_toi", False, {"reason": "no ESPN skater to check"})
    differing: list[Mapping[str, object]] = list(unjoined)
    for row in espn:
        mine = stints.get(row.player)
        if mine is None:
            if row.toi or row.shifts:
                differing.append({"player": row.player, "reason": "no shift of the skater"})
            continue
        differing.extend(_strength_failures(row, mine, tolerance_s))
    return _result("strength_toi", differing, tolerance_s, len(espn))


def strength_of(stint: Stint) -> tuple[str, str]:
    """Return the strength of the home team and of the away team in ``stint``.

    A team with more skaters than the other team is on a power play, and the other team is short
    handed. A team with no goalie plays an extra attacker in place of it, so that skater does not
    count: a 6-on-5 window is even strength, and so is a 5-on-4 window that one team plays with no
    goalie.
    """
    home = len(stint.home_skaters) - (0 if stint.home_goalies else 1)
    away = len(stint.away_skaters) - (0 if stint.away_goalies else 1)
    if home > away:
        return POWER_PLAY, SHORT_HANDED
    if away > home:
        return SHORT_HANDED, POWER_PLAY
    return EVEN_STRENGTH, EVEN_STRENGTH


def _strength_entry(player: int, row: dict[str, int], shifts: int) -> StintStrength:
    return StintStrength(
        player,
        pp_seconds=row.get(POWER_PLAY, 0),
        sh_seconds=row.get(SHORT_HANDED, 0),
        es_seconds=row.get(EVEN_STRENGTH, 0),
        shifts=shifts,
    )


def stint_strengths(stints: Sequence[Stint], shifts: Mapping[int, int]) -> dict[int, StintStrength]:
    """Return the time on ice by strength of each skater of ``stints``, and the shift count.

    ``shifts`` maps a player to the count of that player's merged shifts, because one stint is
    not one shift: a change of another player splits the stint of a player who stays on the ice.
    """
    seconds: dict[int, dict[str, int]] = {}
    for stint in stints:
        home, away = strength_of(stint)
        length = stint.end - stint.start
        for player in stint.home_skaters:
            _add(seconds, player, home, length)
        for player in stint.away_skaters:
            _add(seconds, player, away, length)
    return {
        player: _strength_entry(player, row, shifts.get(player, 0))
        for player, row in seconds.items()
    }


def _add(seconds: dict[int, dict[str, int]], player: int, strength: str, length: int) -> None:
    row = seconds.setdefault(player, {})
    row[strength] = row.get(strength, 0) + length


def merged_shift_counts(intervals: Iterable[Interval], goalies: Iterable[int]) -> dict[int, int]:
    """Return the count of merged shifts of each skater in ``intervals``.

    A goalie is left out, because the ESPN summary of this check holds skaters only. The feed
    writes a short window beside a period end, so it counts here as a shift while ESPN counts it
    as part of the shift next to it. ``SHIFT_COUNT_TOLERANCE`` absorbs the difference.
    """
    skip = set(goalies)
    merged, _ = merge_intervals(intervals)
    return Counter(i.player_id for i in merged if i.player_id not in skip)
