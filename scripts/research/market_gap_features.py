"""The three estimators of the #78 joint test: recency share, team ratings, goalie posterior.

Every function here is pure. The pre-registration that fixes their use is in
``docs/research/2026-12-02-market-gap-round.md``.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammaln

# A rating fit whose gradient is above this did not finish.
GRADIENT_LIMIT = 1.0
_PRIOR_BOUNDS = [(-1.0, 1.0), (-1.0, 1.0), (math.log(1.0), math.log(1e5))]


@dataclass(frozen=True, slots=True)
class RatingRow:
    """The expected goals of one team in one game, and how old the game is."""

    attack: str
    defend: str
    home: bool
    value: float
    age_days: float


@dataclass(frozen=True, slots=True)
class Ratings:
    """A fit of ``log E[value] = intercept + home * at_home + offense - defense``."""

    intercept: float
    home: float
    offense: Mapping[str, float]
    defense: Mapping[str, float]

    def mean(self, attack: str, defend: str, *, home: bool) -> float:
        """Return the expected value of ``attack`` against ``defend``."""
        log_mean = self.intercept + self.home * home
        return math.exp(log_mean + self.offense.get(attack, 0.0) - self.defense.get(defend, 0.0))

    def difference(self, home: str, away: str) -> float:
        """Return the home minus away log rate, without the home term (the Elo has it)."""
        forward = self.offense.get(home, 0.0) - self.defense.get(away, 0.0)
        back = self.offense.get(away, 0.0) - self.defense.get(home, 0.0)
        return forward - back


@dataclass(frozen=True, slots=True)
class GoalieSeason:
    """One goalie in one season: goals saved above expected, expected goals faced, rookie."""

    saved: float
    exposure: float
    new: bool


@dataclass(frozen=True, slots=True)
class GoaliePrior:
    """The talent prior, in goals saved above expected per expected goal faced."""

    new_mean: float
    known_mean: float
    strength: float

    def mean(self, new: bool) -> float:
        """Return the prior mean for a goalie in a first season, or for any other goalie."""
        return self.new_mean if new else self.known_mean


def decayed_share(
    newest_first: Sequence[tuple[float, float]], half_life_games: float, prior_xg: float
) -> float | None:
    """Return the weighted share of expected goals for, shrunk toward one half.

    ``prior_xg`` is the prior strength in expected goals. ``None`` means no exposure at all.
    """
    made = total = 0.0
    for index, (xg_for, xg_against) in enumerate(newest_first):
        if xg_for < 0 or xg_against < 0:
            raise ValueError(
                f"decayed share: game {index} has negative expected goals "
                f"({xg_for}, {xg_against}); refresh the MoneyPuck rows"
            )
        weight = 0.5 ** (index / half_life_games)
        made += weight * xg_for
        total += weight * (xg_for + xg_against)
    if total + prior_xg <= 0:
        return None
    return (made + 0.5 * prior_xg) / (total + prior_xg)


def fit_ratings(rows: Sequence[RatingRow], ridge: float, half_life_days: float) -> Ratings:
    """Fit the ridge Poisson team ratings. The intercept and the home term are not penalized."""
    if not rows:
        return Ratings(0.0, 0.0, {}, {})
    teams = sorted({r.attack for r in rows} | {r.defend for r in rows})
    index = {team: i for i, team in enumerate(teams)}
    count = len(teams)
    attack = np.array([index[r.attack] for r in rows])
    defend = np.array([index[r.defend] for r in rows])
    home = np.array([float(r.home) for r in rows])
    value = np.array([r.value for r in rows])
    weight = 0.5 ** (np.array([r.age_days for r in rows]) / half_life_days)

    def loss(beta: np.ndarray) -> tuple[float, np.ndarray]:
        offense, defense = beta[2 : 2 + count], beta[2 + count :]
        eta = beta[0] + beta[1] * home + offense[attack] - defense[defend]
        mean = np.exp(eta)
        penalty = 0.5 * ridge * (offense @ offense + defense @ defense)
        residual = weight * (mean - value)
        gradient = np.concatenate(
            (
                [residual.sum(), residual @ home],
                np.bincount(attack, residual, count) + ridge * offense,
                -np.bincount(defend, residual, count) + ridge * defense,
            )
        )
        return float(weight @ (mean - value * eta) + penalty), gradient

    start = np.zeros(2 + 2 * count)
    start[0] = math.log(max(float(value.mean()), 1e-6))
    found = minimize(loss, start, jac=True, method="L-BFGS-B", options={"gtol": 1e-7})
    # L-BFGS-B also reports success when the loss stops falling, so check the gradient.
    steepest = float(np.abs(loss(found.x)[1]).max())
    if not found.success or steepest > GRADIENT_LIMIT:
        raise ValueError(
            f"fit ratings on {len(rows)} rows: {found.message}, largest gradient "
            f"{steepest:.3g} (limit {GRADIENT_LIMIT}); check the rows"
        )
    beta = [float(b) for b in found.x]
    return Ratings(
        beta[0],
        beta[1],
        dict(zip(teams, beta[2 : 2 + count], strict=True)),
        dict(zip(teams, beta[2 + count :], strict=True)),
    )


def goal_log_score(means: Sequence[float], goals: Sequence[int]) -> float:
    """Return the mean negative Poisson log likelihood of the goals. Lower is better."""
    mean = np.asarray(means, dtype=float)
    seen = np.asarray(goals, dtype=float)
    if not np.all(mean > 0):
        raise ValueError("goal log score: every goal mean must be above zero; check the fit")
    return float(np.mean(mean - seen * np.log(mean) + gammaln(seen + 1.0)))


def _season_nll(params: np.ndarray, saved: np.ndarray, exposure: np.ndarray, new: np.ndarray):
    new_mean, known_mean, log_strength = params
    mean = np.where(new, new_mean, known_mean) * exposure
    variance = exposure + exposure**2 / np.exp(log_strength)
    return float(0.5 * np.sum(np.log(variance) + (saved - mean) ** 2 / variance))


def fit_goalie_prior(seasons: Sequence[GoalieSeason]) -> GoaliePrior:
    """Fit the prior by maximum likelihood on goalie seasons."""
    usable = [s for s in seasons if s.exposure > 0]
    if not usable:
        raise ValueError("fit goalie prior: no goalie seasons with exposure; widen the range")
    saved = np.array([s.saved for s in usable])
    exposure = np.array([s.exposure for s in usable])
    new = np.array([s.new for s in usable])
    found = minimize(
        _season_nll,
        np.array([0.0, 0.0, math.log(100.0)]),
        args=(saved, exposure, new),
        method="L-BFGS-B",
        bounds=_PRIOR_BOUNDS,
    )
    if not found.success:
        raise ValueError(f"fit goalie prior on {len(usable)} seasons: {found.message}")
    for value, (low, high) in zip(found.x, _PRIOR_BOUNDS, strict=True):
        if not low + 1e-6 < value < high - 1e-6:
            raise ValueError(
                f"fit goalie prior on {len(usable)} seasons: a parameter ({value:.3g}) is on "
                "a bound, so the data does not decide it; check the rows"
            )
    return GoaliePrior(float(found.x[0]), float(found.x[1]), float(math.exp(found.x[2])))


def posterior(
    appearances: Sequence[tuple[float, int, float]],
    prior_mean: float,
    strength: float,
    half_life_days: float | None,
) -> tuple[float, float]:
    """Return the posterior mean and variance of a goalie's talent.

    Each appearance is ``(xg_against, goals_against, age_days)``. No decay when
    ``half_life_days`` is ``None``.
    """
    saved = exposure = 0.0
    for xg_against, goals, age_days in appearances:
        weight = 1.0 if half_life_days is None else 0.5 ** (age_days / half_life_days)
        saved += weight * (xg_against - goals)
        exposure += weight * xg_against
    total = exposure + strength
    return (saved + strength * prior_mean) / total, 1.0 / total
