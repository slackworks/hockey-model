# Ice time forecast (#55)

Uses H1, H4, H5, H8 of [research-harness.md](research-harness.md).
[player-forecasts.md](player-forecasts.md) (#53) reads its exposure from this model.
This model comes first, so #53 starts with it.

## Goal

Forecast each skater's ice time in the next game apart from the per-minute rate, so a role change moves a count forecast through the exposure.

## Scope

- Total ice time, from `skater_games`.
- Ice time by strength, from the stints of [pbp-shift-dataset.md](pbp-shift-dataset.md) (#35).
- The strength states are `ev` (even strength), `pp` (power play), and `sh` (short-handed).
  They follow `reconcile_toi.strength_of`, so the three sum to the time of the skater in the stints.
- Whether a player dresses is out of scope (#436).
  The store has no lineup history, and an absence from a boxscore is not injury evidence (#8).
  Every forecast is conditional on the player dressing.
- Goalies are out of scope.
- The model report does not publish the forecast yet (#456).
  No live feature reads it, so the daily report does not change.

## Data

- A game counts when its game type is 2 or 3 and the result was known at the cutoff.
- A game has a strength split when its event status is `reconciled`, or `provisional` with every check passed.
  A `provisional` game counts, because the newest games carry the role of a player.
- A game with no strength split is missing data for `ev`, `pp`, and `sh`, and never zero time.
- A skater row of a player whose position is goalie is left out.
  The feed can list a backup goalie among the skaters.
- The position of a player is the newest stored one.
  The store holds no position history, so the position is read as a fixed fact of the player.
  `F` covers the NHL codes `C`, `L`, and `R`.
  A stored code outside those five raises, and the message quotes it.

## Model

Each of the four series (`all`, `ev`, `pp`, `sh`) uses the same form, with its own settings.
For player `i` before the cutoff, over the player's own earlier games that hold the series:

1. `ewma_i`: the exponentially weighted mean of the seconds, with half-life `H` games.
2. `n_i`: the weighted count of games.
3. Shrunk: `toi_hat_i = (n_i * ewma_i + N0 * mean_p) / (n_i + N0)`.
   `mean_p` is the mean of the position group in the training seasons.
4. A player with no earlier game gets `mean_p`.
   The store holds a player only from a boxscore, so a player with no NHL game has no position and no forecast.
   A roster caller passes `None` for such a skater.
5. `ev`, `pp`, and `sh` are then scaled so that they sum to `all`.

The training seasons are the 2 seasons before the season of the game.
`fit_toi_model` takes that season from the month of the cutoff, which names the season of the next games, and a caller can name it for a game that ran past the usual end, such as the 2019-20 games in September 2020.
The history of a player reads those seasons, 1 warm-up season before them, and the current season.

### Team scaling

The caller can give the skaters that it assumes to dress for one team, from 15 to 19 of them.
A dressed skater whom the caller cannot name is a `None` entry, and takes the mean skater.
The model then scales each strength state over the roster, so that its sum equals the mean summed skater seconds of a team game in that state in the training seasons.
`all` is the sum of the three states, so the roster sums to the total of the three targets.
The `pp` and `sh` targets come from the games with a strength split.
The `ev` target is the mean summed skater seconds of every training team game, minus those two.
Some overtime games have no split (#513), so the games with a split can hold less time than the average game.
This `ev` rule was added after the first report run. It changes the `scaled` score only, and no headline score or verdict.
The cost is that the `ev` target keeps the special-teams time of a game with no split, which the stints of that game do not give.
Exposure by strength from a source that covers every game, such as the MoneyPuck situations of [moneypuck-situations.md](moneypuck-situations.md), removes that limit.
When the training seasons hold no strength split, the model scales `all` only.
A call for one player does no team scaling.

The targets are league means.
A forecast of the class time of one matchup needs penalty rates (#57), and this model does not have one.

### Spread

The spread of a forecast is the root mean square of the residuals on the training seasons, around the forecast itself.
It is grouped by series, position group, and the count of earlier games: 0, 1 to 4, 5 to 19, and 20 or more.
A group with fewer than 30 residuals takes the spread of all residuals of its series and position group.
The predictive distribution is a normal with `toi_hat` as location and the spread as scale, truncated at 0.
Team scaling changes the location only.

## Pre-registration

This section was committed before the first score.

### Hypothesis

The shrunk weighted mean has a lower next-game MAE (mean absolute error) of `all` than both baselines.

### Baselines

1. The ice time of the last game.
2. The mean of the last 10 games.

A player with no earlier game gets `mean_p` in both baselines.
Each baseline gets its own residual spread, built as the spread of the model is.

### Selection

For each series, choose `H` from `{1, 2, 3, 5, 8, 13, 21}` and `N0` from `{0, 0.5, 1, 2, 4, 8}`.
The score is the next-game MAE over every skater game of the seasons 2015-16 through 2021-22.
It scores each series before the scaling of model step 5.
Each season uses the position means of the 2 seasons before it, and the selection starts at the first season that has both of them; on the store of 2026-12-08 that is 2016-17.
No later season takes part in the selection.

### Folds

Each season from 2016-17 through 2025-26 is scored with league values from the 2 seasons before it.
The primary seasons are 2022-23 through 2025-26, because they took no part in the selection.
No season from 2026-27 is read.

### Scores

- MAE and the normal log score of next-game seconds.
- The share of observed values inside the central 80% interval, and the mean width.
- The paired difference of the model and each baseline, as the mean per game with a 95% block bootstrap interval.

### Slices

Each slice uses earlier games only.

- Position group.
- Role change: the mean `all` of the last 5 games differs by 180 seconds or more from the mean of up to 10 games before them.
  It needs 10 or more earlier games.
- Sparse history: fewer than 10 earlier games.
- Traded: a game of the last 10 was for another franchise than this game.

### Roster assumption

The headline scores use no team scaling.
A second score scales each team game over the skaters who did dress.
The model does not know that list before a game, so this score is conditional on a correct roster assumption.
It is not a pregame result.

### Verdict

The hypothesis is supported when the 95% interval of the model minus each baseline is below 0 on the primary seasons.
Each strength series gets the same reading on its own.
The result is exploratory (H4), and it promotes nothing.

## Result

The report is [2026-12-08-toi-forecast.md](../research/2026-12-08-toi-forecast.md), on the primary seasons 2022-23 through 2025-26.

- The hypothesis is supported. The MAE of total ice time is 114.7 seconds, against 142.0 for the last game and 118.2 for the last 10 games.
- `ev`, `pp`, and `sh` are supported on the same rule.
- The model also beats both baselines after a role change, with a sparse history, and after a trade.
- Scaling over the skaters who did dress lowers the error by about 1 second. That list is not known before a game.
- The 80% interval holds about 82 to 84% of total and even strength values, but only about 42% of `pp` and `sh` values.
  Exact zeros are 36% of `pp` rows and 39% of `sh` rows, and one spread serves every role of a position group.

## Code

- `player_model/usage.py`: the skater games of the store, with the strength split.
- `player_model/toi_state.py`: the pure math of the model.
- `player_model/exposure.py`: `fit_toi_model(conn, cutoff)`, and `expected_toi(conn, nhl_id, cutoff, *, roster=None) -> ToiForecast` with `mean`, `sd`, `games`, and `by_strength`.
- `backtest/toi_select.py`: the selection.
- `backtest/toi_eval.py` and `backtest/toi_report.py`: the evaluation and its Markdown.
- `scripts/research/toi_forecast.py`: runs the selection and writes the report. `hockey_model/backtest/research_run.py` holds what the report scripts share.

## Left for later work

- Joint draws of ice time across a roster, and their use with count rates, need the count model (#53) and shared draws (#52).
- The count score with this exposure against the older exposure needs the count model (#53).

## Calls made

- Conditional on dressing, because no pregame lineup history exists.
- A shrunk weighted mean, because it reacts to a role change and needs two tuning numbers.
- The spread groups use the count of games and not `n_i`, because `n_i` has a low ceiling at a short half-life.
