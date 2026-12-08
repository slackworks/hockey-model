"""The ice time forecast of a skater, apart from the per-minute rate (#55).

Every forecast is conditional on the player dressing: the store holds no lineup history, so the
model does not say who plays. It reads only games that were over at the cutoff.
Design: docs/design/toi-forecast.md
"""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from hockey_model.game_day import game_day_of
from hockey_model.game_model.seasons import season_of
from hockey_model.player_model.toi_state import (
    NO_HISTORY,
    SETTINGS,
    STRENGTHS,
    History,
    League,
    Series,
    advance,
    fit_league,
    history_start,
    predict,
    scale_team,
    training_seasons,
)
from hockey_model.player_model.usage import GOALIE_GROUP, player_groups, skater_games
from hockey_model.types import MissingProjectionError

# The skaters that a team dresses, and the fewest and the most that a roster can name. A team
# with a short bench still plays the whole of its ice time.
DRESSED_SKATERS = 18
MIN_ROSTER_SKATERS = 15
MAX_ROSTER_SKATERS = 19


@dataclass(frozen=True, slots=True)
class Duration:
    """A time on ice in seconds: the forecast and its spread.

    The predictive distribution is a normal with ``mean`` as location and ``sd`` as scale,
    truncated at 0.
    """

    mean: float
    sd: float


@dataclass(frozen=True, slots=True)
class ToiForecast:
    """The next-game ice time of one skater, when that skater dresses.

    ``games`` is the count of earlier games that the forecast read. ``by_strength`` holds
    ``ev``, ``pp``, and ``sh``, whose means sum to ``mean``. It is None when the training
    seasons hold no usable stints.
    """

    nhl_id: int
    mean: float
    sd: float
    games: int
    by_strength: Mapping[Series, Duration] | None


@dataclass(frozen=True, slots=True)
class ToiModel:
    """The ice time model as known at one cutoff. Build it with ``fit_toi_model``."""

    league: League
    histories: Mapping[int, History]
    groups: Mapping[int, str]

    def forecast(self, nhl_id: int) -> ToiForecast:
        """Return the forecast of one skater, with no team scaling.

        Raises ``MissingProjectionError`` for a goalie and for a player that is not stored.
        """
        return self._build(nhl_id, self._means(nhl_id))

    def team_forecast(self, roster: Sequence[int | None]) -> dict[int, ToiForecast]:
        """Return the forecasts of the skaters assumed to dress for one team.

        The means of each strength state sum to the mean time of a team game in that state.
        A None entry is a dressed skater with no known id. It takes the share of a mean skater
        and gets no forecast. Team scaling changes a mean and keeps its spread.
        """
        _check_roster(roster)
        mean_skater = {
            series: target / DRESSED_SKATERS for series, target in self.league.targets.items()
        }
        raw = [mean_skater if nhl_id is None else self._means(nhl_id) for nhl_id in roster]
        scaled = scale_team(raw, self.league.targets)
        return {
            nhl_id: self._build(nhl_id, means)
            for nhl_id, means in zip(roster, scaled, strict=True)
            if nhl_id is not None
        }

    def _group(self, nhl_id: int) -> str:
        group = self.groups.get(nhl_id)
        if group is None:
            raise MissingProjectionError(
                f"forecast ice time: no stored player {nhl_id}; run `hockey-model refresh`"
            )
        if group == GOALIE_GROUP:
            raise MissingProjectionError(
                f"forecast ice time: player {nhl_id} is a goalie; the model forecasts skaters only"
            )
        return group

    def _means(self, nhl_id: int) -> dict[Series, float]:
        history = self.histories.get(nhl_id, NO_HISTORY)
        return predict(history, self._group(nhl_id), self.league.means, SETTINGS)

    def _build(self, nhl_id: int, means: Mapping[Series, float]) -> ToiForecast:
        history, group = self.histories.get(nhl_id, NO_HISTORY), self._group(nhl_id)
        found = {
            series: Duration(mean, self.league.spread(series, group, history[series].games))
            for series, mean in means.items()
        }
        total = found[Series.ALL]
        states = {series: found[series] for series in STRENGTHS if series in found}
        return ToiForecast(nhl_id, total.mean, total.sd, history[Series.ALL].games, states or None)


def _check_roster(roster: Sequence[int | None]) -> None:
    if not MIN_ROSTER_SKATERS <= len(roster) <= MAX_ROSTER_SKATERS:
        raise ValueError(
            f"scale the ice time of a roster: got {len(roster)} skaters; pass the "
            f"{MIN_ROSTER_SKATERS} to {MAX_ROSTER_SKATERS} skaters who dress, with None for "
            "a skater whom you cannot name"
        )
    twice = [nhl_id for nhl_id, count in Counter(roster).items() if count > 1 and nhl_id]
    if twice:
        raise ValueError(
            f"scale the ice time of a roster: player {twice[0]} is named twice; name each "
            "skater once"
        )


def fit_toi_model(
    conn: sqlite3.Connection, cutoff: datetime, *, season: int | None = None
) -> ToiModel:
    """Return the ice time model that reads only games that were over at ``cutoff``.

    For one game, pass the earlier of the time of the forecast and the start of the game. The
    call reads some seasons of stints, which takes seconds on a full store, so one model
    serves every skater of a run.

    ``season`` is the season of the game to forecast, and it sets the training seasons before
    it. The default is the season that the month of ``cutoff`` starts, which is the season of
    the next games. Name it for a game of a season that ran past the usual end, such as the
    games of 2019-20 in September 2020.
    """
    if cutoff.utcoffset() is None:
        raise ValueError(
            f"fit the ice time model: the cutoff {cutoff.isoformat()} has no time zone; pass "
            "an aware datetime, such as one in UTC"
        )
    season = season_of(game_day_of(cutoff)) if season is None else season
    games = skater_games(conn, (history_start(season), season), cutoff)
    held = {game.season for game in games}
    missing = [before for before in training_seasons(season) if before not in held]
    if missing:
        raise ValueError(
            f"fit the ice time model: no skater game in season {missing[0]}, which is one of "
            f"the training seasons of {season}; refresh season {missing[0]}"
        )
    histories: dict[int, History] = defaultdict(lambda: NO_HISTORY)
    for game in games:
        histories[game.nhl_id] = advance(histories[game.nhl_id], game, SETTINGS)
    return ToiModel(fit_league(games, season, SETTINGS), dict(histories), player_groups(conn))


def expected_toi(
    conn: sqlite3.Connection,
    nhl_id: int,
    cutoff: datetime,
    *,
    roster: Sequence[int | None] | None = None,
) -> ToiForecast:
    """Return the next-game ice time of one skater, as known at ``cutoff``.

    With ``roster``, the skaters assumed to dress for the team of the player, the forecast is
    scaled so that the roster sums to the ice time of a team. The call fits a model each time:
    use ``fit_toi_model`` for more than one skater.
    """
    if roster is not None and nhl_id not in roster:
        raise ValueError(
            f"forecast ice time: player {nhl_id} is not in the roster; add the player or "
            "pass no roster"
        )
    model = fit_toi_model(conn, cutoff)
    return model.forecast(nhl_id) if roster is None else model.team_forecast(roster)[nhl_id]
