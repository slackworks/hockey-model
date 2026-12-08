"""The research report of the ice time forecast (#55): its numbers and its Markdown.

The report is exploratory. It states a negative result in the same form as a positive one.
Design: docs/design/toi-forecast.md
"""

from collections.abc import Sequence
from typing import Any

from hockey_model.backtest.research_run import grid_edges
from hockey_model.backtest.toi_eval import DEFAULT_PLAN, SLICES, Plan, evaluate
from hockey_model.backtest.toi_select import (
    HALF_LIVES,
    PRIORS,
    select_settings,
    selection_seasons,
)
from hockey_model.game_model.seasons import SELECT_TRAIN
from hockey_model.player_model.toi_state import (
    SETTINGS,
    Series,
    SkaterGame,
    training_seasons,
)

_SCOPES = (("primary", "Primary seasons"), ("all", "All scored seasons"))
_SLICE_NAMES = {
    "all": "All skaters",
    "F": "Forwards",
    "D": "Defence",
    "role_change": "Role change",
    "sparse": "Sparse history",
    "traded": "Traded",
}


def toi_result(
    games: Sequence[SkaterGame],
    plan: Plan = DEFAULT_PLAN,
    select: tuple[int, int] = SELECT_TRAIN,
) -> dict[str, Any]:
    """Run the selection and the evaluation of ``games``.

    Raises ``ValueError`` when the games do not hold a season that the plan needs, and
    ``RuntimeError`` when the selection does not give every series of the constants of the
    model. A report over such games would describe a model that does not ship.
    """
    _check_seasons(games, plan)
    select = selection_seasons(games, select)
    chosen = select_settings(games, select)
    missing = [series.value for series in Series if series not in chosen]
    if missing:
        raise RuntimeError(
            f"write the ice time report: the selection holds no game for {', '.join(missing)}; "
            "the selection seasons need stints, so run `hockey-model store reconcile` for them"
        )
    differs = [
        f"{series.value}: chosen {choice.settings}, constant {SETTINGS[series]}"
        for series, choice in chosen.items()
        if choice.settings != SETTINGS[series]
    ]
    if differs:
        raise RuntimeError(
            f"write the ice time report: the selection does not match SETTINGS "
            f"({'; '.join(differs)}); set the constants in player_model/toi_state.py first"
        )
    settings = {
        series.value: {
            "half_life": choice.settings.half_life,
            "prior": choice.settings.prior,
            "selection_mae": choice.mae,
            "selection_games": choice.games,
        }
        for series, choice in chosen.items()
    }
    return {
        "plan": {
            "select": list(select),
            "score": list(plan.score),
            "primary": list(plan.primary),
        },
        "settings": settings,
        **evaluate(games, plan),
    }


# A season code counts its start year twice, so the next season adds this to the code.
SEASON_STEP = 10001


def _check_seasons(games: Sequence[SkaterGame], plan: Plan) -> None:
    """Raise unless every season that the plan names holds a game."""
    if not games:
        raise ValueError(
            "write the ice time report: the store holds no skater game of the plan; give --db "
            "a store with the earlier seasons, or run `hockey-model refresh --backfill-from`"
        )
    held = {game.season for game in games}
    missing = [season for season in range(plan.score[0], plan.score[1] + 1, SEASON_STEP)]
    missing = [season for season in missing if season not in held]
    if missing:
        raise ValueError(
            f"write the ice time report: no skater game in season {missing[0]}, which the plan "
            f"scores from {plan.score[0]} to {plan.score[1]}; refresh that season"
        )
    earlier = [season for season in training_seasons(plan.score[0]) if season not in held]
    if earlier:
        raise ValueError(
            f"write the ice time report: no skater game in season {earlier[0]}, which is one of "
            f"the training seasons of {plan.score[0]}; refresh that season"
        )


GRID = {"half_life": HALF_LIVES, "prior": PRIORS}


def edge_notes(settings: dict[str, Any]) -> list[str]:
    """Return one line for each chosen value that sits at an end of its grid."""
    found = []
    for series, entry in settings.items():
        for name, chosen in grid_edges(entry, GRID):
            note = f"- `{series}` chose `{name}` = {chosen:g}, at an end of its grid."
            # A prior of 0 is the lowest value that has a meaning.
            if (name, chosen) != ("prior", 0):
                note += " A value outside the grid can score better, and this run did not try one."
            found.append(note)
    return found


def _season(season: int) -> str:
    return f"{season // 10000}-{season % 100:02d}"


def _range(seasons: Sequence[int]) -> str:
    return f"{_season(seasons[0])} through {_season(seasons[1])}"


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [f"| {' | '.join(header)} |", f"| {' | '.join('---' for _ in header)} |"]
    return [*lines, *(f"| {' | '.join(row)} |" for row in rows), ""]


def _interval(entry: dict[str, Any], places: int = 2) -> str:
    mean = f"{entry['mean_difference']:+.{places}f}"
    if entry["interval"] is None:
        return f"{mean} (too few games for an interval)"
    low, high = entry["interval"]
    return f"{mean} [{low:+.{places}f}, {high:+.{places}f}]"


def _scores(entry: dict[str, Any]) -> list[str]:
    estimators = _table(
        ("Estimator", "MAE (s)", "Log score", "80% coverage", "Width (s)"),
        [
            (
                f"`{name}`",
                f"{e['mae']:.2f}",
                f"{e['log_score']:.4f}",
                f"{e['coverage']:.1%}",
                f"{e['width']:.1f}",
            )
            for name, e in entry["estimators"].items()
        ],
    )
    differences = _table(
        ("Paired difference per game", "MAE (s), 95% interval", "Log score, 95% interval"),
        [
            (f"`{name}`", _interval(d["mae"]), _interval(d["log_score"], 4))
            for name, d in entry["differences"].items()
        ],
    )
    return [f"{entry['games']} games, {entry['rows']} skater games.", "", *estimators, *differences]


def _series_lines(scores: dict[str, Any]) -> list[str]:
    lines = []
    for scope, title in _SCOPES:
        for series, parts in scores[scope].items():
            lines += [f"### {title}: `{series}`", "", *_scores(parts["all"])]
    return lines


def _slice_rows(parts: dict[str, Any]) -> list[tuple[str, ...]]:
    rows = []
    for name in SLICES[1:]:
        entry = parts.get(name)
        if entry is None:
            continue
        mae = {key: value["mae"] for key, value in entry["estimators"].items()}
        differences = entry["differences"]
        rows.append(
            (
                _SLICE_NAMES[name],
                str(entry["rows"]),
                f"{mae['model']:.2f}",
                f"{mae['last_game']:.2f}",
                f"{mae['last_10']:.2f}",
                _interval(differences["model_minus_last_game"]["mae"]),
                _interval(differences["model_minus_last_10"]["mae"]),
            )
        )
    return rows


def _slice_lines(primary: dict[str, Any]) -> list[str]:
    header = (
        "Slice",
        "Skater games",
        "`model`",
        "`last_game`",
        "`last_10`",
        "`model` minus `last_game`",
        "`model` minus `last_10`",
    )
    lines = []
    for series, parts in primary.items():
        lines += [f"### `{series}`", "", *_table(header, _slice_rows(parts))]
    return lines


def _coverage_lines(coverage: dict[str, Any]) -> list[str]:
    return _table(
        (
            "Season",
            "Games",
            "Skater games",
            "With a strength split",
            "Team games scaled",
            "Of them, outside 15 to 19 skaters",
        ),
        [
            (
                _season(int(season)),
                str(row["games"]),
                str(row["rows"]),
                f"{row['rows_with_split']} ({row['rows_with_split'] / row['rows']:.1%})",
                str(row["team_games_scaled"]),
                str(row["team_games_outside_roster"]),
            )
            for season, row in coverage.items()
        ],
    )


def _setting_lines(settings: dict[str, Any]) -> list[str]:
    table = _table(
        ("Series", "Half-life (games)", "Prior (games)", "Selection MAE (s)", "Skater games"),
        [
            (
                f"`{series}`",
                f"{s['half_life']:g}",
                f"{s['prior']:g}",
                f"{s['selection_mae']:.2f}",
                str(s["selection_games"]),
            )
            for series, s in settings.items()
        ],
    )
    notes = edge_notes(settings)
    return [*table, *notes, ""] if notes else table


_LIMITS = (
    "- Every forecast is conditional on the player dressing. The report does not say who plays "
    "(#436).",
    "- The `scaled` estimator reads the list of skaters who did dress. A forecast does not know "
    "that list before a game, so `scaled` is not a pregame result.",
    "- The team targets are league means. No forecast uses the penalties of its own game, and "
    "no team keeps its own special teams time (#57).",
    "- A game with no usable stints is missing data for `ev`, `pp`, and `sh`. Most overtime "
    "games from 2020-21 are in that group (#403), so those three series do not score them.",
    "- The position of a player is the newest stored one.",
    "- Many skater games hold exactly 0 seconds in `pp` and `sh`, and the interval of a "
    "truncated normal never holds an exact 0. One spread also serves every role of a position "
    "group. The coverage of those two series is therefore far from 80%, and their spread is a "
    "poor measure of the doubt about one skater.",
    "- The count score with this exposure, and joint draws across a roster, need the count "
    "model (#53) and shared draws (#52). This report does not measure them.",
)


def markdown(result: dict[str, Any]) -> str:
    """Return the report."""
    plan = result["plan"]
    lines = [
        "# Ice time forecast against the last game and the last ten games (#55)",
        "",
        "This report is exploratory. Earlier work read every scored season, so no result here "
        "promotes a model.",
        f"Code commit: `{result['commit']}`.",
        "Method and pre-registration: [toi-forecast.md](../design/toi-forecast.md).",
        "The numbers and the store fingerprint are in the JSON file beside this report.",
        "",
        "## Result",
        "",
        f"The rule reads the primary seasons, {_range(plan['primary'])}.",
        "A series is supported when the 95% interval of the model minus each baseline is below 0 "
        "in mean absolute error (MAE).",
        "",
        *(f"- `{series}`: {found}." for series, found in result["verdicts"].items()),
        "",
        "No live feature changes.",
        "",
        "## Settings chosen on the selection seasons",
        "",
        f"The selection reads {_range(plan['select'])} only.",
        "",
        *_setting_lines(result["settings"]),
        "## Scores",
        "",
        "A negative difference favors the first name. All scored seasons are "
        f"{_range(plan['score'])}, and they include the selection seasons.",
        "",
        *_series_lines(result["scores"]),
        "## Slices of the primary seasons",
        "",
        "Each slice reads earlier games only. The MAE columns are in seconds.",
        "",
        *_slice_lines(result["scores"]["primary"]),
        "## Data coverage",
        "",
        *_coverage_lines(result["coverage"]),
        "## Limits",
        "",
        *_LIMITS,
    ]
    return "\n".join(lines) + "\n"
