"""The strength class of each stint, and the strength totals of a game (#41).

A class is seen from one team, so the two teams of a stint hold mirror classes: a power play of
one team is the penalty kill of the other. The time is team clock time, never summed player
time. The module is pure. Design: docs/design/strength-rates.md
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from hockey_model.reconcile_toi import TOI_TOLERANCE_S
from hockey_model.stints import Stint, stint_at

MIN_SKATERS = 3
MAX_SKATERS = 5
# An empty net lets a sixth skater on.
MAX_SKATERS_EMPTY_NET = 6


class StrengthClass(StrEnum):
    """The state of the ice, from the side of one team."""

    EV5 = "ev5"
    EV4 = "ev4"
    EV3 = "ev3"
    PP1 = "pp1"
    PK1 = "pk1"
    PP2 = "pp2"
    PK2 = "pk2"
    EN_FOR = "en_for"  # the net of the team is empty
    EN_AGAINST = "en_against"  # the net of the other team is empty
    OTHER = "other"


_MIRRORS = {
    StrengthClass.PP1: StrengthClass.PK1,
    StrengthClass.PP2: StrengthClass.PK2,
    StrengthClass.EN_FOR: StrengthClass.EN_AGAINST,
}
_MIRRORS |= {theirs: mine for mine, theirs in _MIRRORS.items()}
_EVEN = {5: StrengthClass.EV5, 4: StrengthClass.EV4, 3: StrengthClass.EV3}
# The class of a team by its lead in skaters.
_BY_LEAD = {
    1: StrengthClass.PP1,
    2: StrengthClass.PP2,
    -1: StrengthClass.PK1,
    -2: StrengthClass.PK2,
}


@dataclass(frozen=True, slots=True)
class GoalMark:
    """One goal: its place on the clock and the side that scored it."""

    period: int
    second: int
    home: bool
    penalty_shot: bool = False


@dataclass(frozen=True, slots=True)
class TeamTotals:
    """The seconds and the goals for of one team in each class. A class with none is absent."""

    seconds: Mapping[StrengthClass, int]
    goals: Mapping[StrengthClass, int]


def mirror(strength: StrengthClass) -> StrengthClass:
    """Return the class of the other team."""
    return _MIRRORS.get(strength, strength)


def _empty_net(home: int, away: int, *, home_empty: bool) -> tuple[StrengthClass, StrengthClass]:
    pulled, other = (home, away) if home_empty else (away, home)
    if not (MIN_SKATERS <= pulled <= MAX_SKATERS_EMPTY_NET and MIN_SKATERS <= other <= MAX_SKATERS):
        return StrengthClass.OTHER, StrengthClass.OTHER
    mine = StrengthClass.EN_FOR if home_empty else StrengthClass.EN_AGAINST
    return mine, mirror(mine)


def _two_goalies(home: int, away: int) -> tuple[StrengthClass, StrengthClass]:
    if not all(MIN_SKATERS <= count <= MAX_SKATERS for count in (home, away)):
        return StrengthClass.OTHER, StrengthClass.OTHER
    mine = _EVEN[home] if home == away else _BY_LEAD[home - away]
    return mine, mirror(mine)


def classify(stint: Stint) -> tuple[StrengthClass, StrengthClass]:
    """Return the class of the home team and of the away team in ``stint``."""
    goalies = len(stint.home_goalies), len(stint.away_goalies)
    home, away = len(stint.home_skaters), len(stint.away_skaters)
    if goalies == (1, 1):
        return _two_goalies(home, away)
    if sorted(goalies) == [0, 1]:
        return _empty_net(home, away, home_empty=goalies[0] == 0)
    return StrengthClass.OTHER, StrengthClass.OTHER


def _goal_class(stints: Sequence[Stint], goal: GoalMark) -> StrengthClass:
    """Return the class of the scoring team at the second of ``goal``."""
    stint = stint_at(stints, goal.period, goal.second)
    if stint is None:
        raise ValueError(
            f"strength totals: no stint owns the goal at period {goal.period} second "
            f"{goal.second}; run store reconcile again"
        )
    if goal.penalty_shot:
        return StrengthClass.OTHER
    return classify(stint)[0 if goal.home else 1]


def game_totals(
    stints: Sequence[Stint], goals: Sequence[GoalMark]
) -> tuple[TeamTotals, TeamTotals]:
    """Return the strength totals of the home team and of the away team."""
    seconds: tuple[Counter[StrengthClass], Counter[StrengthClass]] = Counter(), Counter()
    scored: tuple[Counter[StrengthClass], Counter[StrengthClass]] = Counter(), Counter()
    for stint in stints:
        for side, strength in enumerate(classify(stint)):
            seconds[side][strength] += stint.end - stint.start
    for goal in goals:
        scored[0 if goal.home else 1][_goal_class(stints, goal)] += 1
    return (
        TeamTotals(dict(seconds[0]), dict(scored[0])),
        TeamTotals(dict(seconds[1]), dict(scored[1])),
    )


def totals_problem(
    home: TeamTotals, away: TeamTotals, score: tuple[int, int], length: int
) -> str | None:
    """Return why the totals of a game do not reconcile, or None when they do.

    ``score`` is the home and away goals of the final score without the shootout goal.
    ``length`` is the playing time of the game in seconds.
    """
    played = sum(home.seconds.values())
    if not played:
        return "the stints hold no time"
    if abs(played - length) > TOI_TOLERANCE_S:
        return f"the stints hold {played} seconds, and the game played {length}"
    if {mirror(c): s for c, s in home.seconds.items()} != dict(away.seconds):
        return "the class seconds of the two teams do not mirror"
    for side, totals, final in (("home", home, score[0]), ("away", away, score[1])):
        found = sum(totals.goals.values())
        if found != final:
            return f"the {side} goals of the stints are {found}, and the final score has {final}"
    return None
