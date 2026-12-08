"""The starting goalie read that ESPN and Daily Faceoff both produce."""

from dataclasses import dataclass
from datetime import datetime

from hockey_model.game import StarterSource, StarterStatus


@dataclass(frozen=True, slots=True)
class StarterRead:
    """One source's report of the goalie who starts for one team in one game."""

    start: datetime
    team: str
    # None means that the source read this side and named no goalie.
    goalie_name: str | None
    status: StarterStatus
    source: StarterSource
