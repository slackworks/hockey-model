"""The basis of each feature: what a fit read under each feature name (#36).

A fit saves this record, and a load compares it with the running code. A feature that keeps its
name and changes its source, window, or as-of rule is then refused. A formula change still needs
a new ``SPEC_REVISION``, which the basis holds through the model version.
"""

import json
from collections.abc import Sequence
from typing import Any

from hockey_model.game_model.elo import ELO_HOME_ADV, ELO_INITIAL, ELO_K
from hockey_model.game_model.features import FORM_WINDOW, GOALIE_WINDOW, REST_CAP_DAYS
from hockey_model.game_model.goalies import STARTER_WINDOW
from hockey_model.game_model.logistic import GRADIENT_TOLERANCE, L2, MAX_ITERATIONS
from hockey_model.game_model.seasons import ELO_BURN_IN, FIT_FIRST
from hockey_model.model_version import model_version
from hockey_model.store.reads import RESULT_DELAY

_AS_OF = "games that were over at the earlier of as_of and the game start"
_ACROSS_SEASONS = "the newest games of the franchise or goalie, across seasons"


def _entry(name: str, source: str, window: str) -> dict[str, str]:
    return {
        "name": name,
        "source": source,
        "window": window,
        "season_rule": _ACROSS_SEASONS,
        "as_of_rule": _AS_OF,
    }


def _feature_entry(name: str) -> dict[str, str]:
    """Return the basis of one feature. The windows are read on each call."""
    if name == "xg_form":
        return _entry(name, "mp_team_games", f"mean expected-goals share of {FORM_WINDOW} games")
    if name == "goalie_gsax":
        window = f"mean goals saved above expected of {GOALIE_WINDOW} games of the starter"
        return _entry(name, "mp_goalie_games", window)
    if name == "rest":
        return _entry(name, "games", f"days since the last game, capped at {REST_CAP_DAYS}")
    raise ValueError(f"feature basis: no basis for the feature {name!r}; add it in basis.py")


def feature_basis(features: Sequence[str]) -> dict[str, Any]:
    """Return the basis of ``features``, in their fit order, with the shared constants."""
    return {
        "model_version": model_version(features),
        "features": [_feature_entry(name) for name in features],
        "elo": {"initial": ELO_INITIAL, "k": ELO_K, "home_advantage": ELO_HOME_ADV},
        "elo_burn_in_season": ELO_BURN_IN,
        "fit_first_season": FIT_FIRST,
        "result_delay_seconds": RESULT_DELAY.total_seconds(),
        "starter_window": STARTER_WINDOW,
    }


def running_basis(features: Sequence[str]) -> dict[str, Any]:
    """Return the basis of this code in the form that a saved record reads back."""
    return json.loads(json.dumps(feature_basis(features)))


def hyperparameters() -> dict[str, Any]:
    """Return the settings of the logistic fit."""
    return {
        "l2": L2,
        "max_iterations": MAX_ITERATIONS,
        "gradient_tolerance": GRADIENT_TOLERANCE,
        "elo": {"initial": ELO_INITIAL, "k": ELO_K, "home_advantage": ELO_HOME_ADV},
    }
