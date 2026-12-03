# Even-strength and special-teams rates (#41)

Uses H3 to H5 and H8 of [research-harness.md](research-harness.md).

## Goal

Split each team's scoring into strength classes, each with its own team clock time.
Match a team's power play with the opponent's penalty kill.
This is a research feature. `FEATURES`, the live fit, and the daily report do not change.

## Data

The stints and the play-by-play events of [pbp-shift-dataset.md](pbp-shift-dataset.md) (#35).
A game feeds a rate only when its event status is `reconciled`.
Each reconciliation check that can fail also puts the time of a strength class in doubt, so an `incomplete` game does not feed a rate.

The earlier plan had a first phase on the MoneyPuck situation rows.
That table is not built, and the stints give the same split with more classes, so this work starts from the stints.
The rates therefore count goals, not expected goals: the play-by-play holds no shot value.

## Strength classes

One class for each team in each stint, from the count of skaters and goalies on the ice.

| Class | State, from the side of the team |
| --- | --- |
| `ev5`, `ev4`, `ev3` | both goalies in, equal skaters |
| `pp1`, `pk1` | both goalies in, one skater more or fewer |
| `pp2`, `pk2` | both goalies in, two skaters more or fewer |
| `en_for` | the goalie of the team is off, the other goalie is in |
| `en_against` | the other goalie is off, the goalie of the team is in |
| `other` | any other state: no goalie on both sides, two goalies, or a skater count outside the rules |

A goal belongs to the stint that owns its second (`stint_at`), so a power-play goal that ends a penalty counts for the power play.
A penalty shot (situation code `0101` or `1010`) counts in `other`, because no player change shows it.
A shootout goal counts nowhere.

The strength totals of a game reconcile when:

1. The class seconds of each team add to the playing time of the game, within `TOI_TOLERANCE_S`.
2. The seconds of each class of one team equal the seconds of the mirror class of the other team.
3. The class goals of each team add to the final score without the shootout goal.

The playing time is regulation, or regulation and the whole overtime when a shootout follows.
An overtime with no shootout ends on its goal.
A game that does not reconcile feeds no rate.
The report counts it, and `faults` in the JSON file names it with the detail.

## Rates

`rate = (goals + K * league_rate) / (seconds + K)`, in goals per second, where `K` is a prior weight in seconds.
The seconds are team clock time, never summed player time.

- `ev_off` and `ev_def` come from `ev5`, with the prior weight `K_EV`.
- `pp_off` comes from the `pp1` goals and `pp1` seconds of the team.
- `pk_def` comes from the goals against and the seconds of the `pk1` time of the team.
- Both special-teams rates use the prior weight `K_ST`.
- Every other class uses the league rate. These classes are too sparse for a team rate, so the shrinkage is total.

The team history is the last `RATE_WINDOW` reconciled games of the franchise that were over before the cutoff.
The league rates and the class seconds per team game come from all reconciled games of the seasons before the scored season.

## Forecast

`mu_home = sum over classes of T[c] * rate_home_for[c] * rate_away_against[mirror c] / league[c]`

- `T[c]` is the league mean of seconds of class `c` per team game. No penalty minute of the forecast game goes in.
- The class times add to the mean game length of the training seasons, overtime included. A shootout adds no time and no goal.
- The away side is symmetric.
- The winner feature is `strength_xg = log(mu_home / mu_away)`.

## Fallback when split data are missing

The game takes the aggregate v1 goal rates (`aggregate_goal_rates`, the live path) for both sides, and `strength_xg` is the log of their ratio, when:

- a team has fewer than `MIN_TEAM_GAMES = 10` reconciled games before the cutoff, or
- the training seasons hold no reconciled even-strength time.

The forecast carries a note that names the reason and the team.
The report counts the fallback games by season.
It also counts the games where `v1` itself had no MoneyPuck values.

The evaluation stops with an error when more than `MAX_FALLBACK_SHARE` of the selection games or of the primary games take the fallback.
Without split data every difference is zero, and a zero difference would read as a negative result.

## Pre-registration

This section was committed before any score was computed.
Every season through 2025-26 was inspected by earlier work, so every result is exploratory and promotes nothing.
No 2026-27 game is scored, so the confirmation cohort stays unspent.
The experiment registry takes no feature outside its closed list, so this report is a research report under H4, not a registry record.

Hypothesis: matched strength rates forecast team goals and winners better than the aggregate v1 form.

Estimators:

1. `v1`: the aggregate goal rates of the live model, from MoneyPuck expected goals over ten games.
2. `aggregate`: one class for all play, with the same shrinkage estimator on the same stint goals. This control separates the effect of the split from the effect of goals in place of expected goals.
3. `strength`: the matched strength rates.

Selection, on the `SELECT_TRAIN` seasons only, by the mean Poisson log score of team goals:

- `RATE_WINDOW` in 20, 41, 82 games.
- `K_EV` in 5, 10, 20, 40, 80 games of 2,900 seconds each.
- `K_ST` in 10, 20, 40, 80, 160 games of 300 seconds each.
- `aggregate` takes its window and its prior weight (5, 10, 20, 40, 80 games of 3,600 seconds) by the same rule.

Folds: each season of `EXPLORATION` is scored with league values from earlier seasons.

Primary reading: 2022-23 through 2025-26, which are outside the selection seasons.
The report gives all `EXPLORATION` seasons also.

Goal forecasts: the paired difference of the Poisson log score per game, home plus away, against `v1` and against `aggregate`.
The report also gives the mean forecast, the mean observed goals, and the coverage and width of the 80% interval.
The observed count is the final score without the shootout goal.

Win probabilities: walk-forward logistic fits, fit on the seasons from `FIT_FIRST` through the season before the scored one, with the Elo.
The reference is `xg_form, rest`.
The candidates are `strength_xg, rest`, `xg_form, strength_xg, rest`, and `aggregate_xg, rest`.
The score is the paired log loss difference against the reference.

Intervals: the 95% block bootstrap of the paired difference (`block_bootstrap_mean_ci`).
A result supports the hypothesis only when the upper end of the interval is below zero in the primary reading.
Any other result is recorded as not supported.

## Result (2026-12-02)

[2026-12-02-strength-rates.md](../research/2026-12-02-strength-rates.md) holds the numbers.
The hypothesis is not supported for split rates with league mean class times.
That is the only form this run tested.

- Goal forecasts beat `v1` in the primary reading, but the one-class `aggregate` control beats `v1` by as much, and the split does not beat the control.
- Win probabilities with `strength_xg` in place of `xg_form` are worse than the reference, and beside `xg_form` they add nothing that the interval can tell from zero.
- `strength` chose the longest `RATE_WINDOW` of its grid, so a longer window is an open question.
- No production feature changes, and this `strength_xg` is not a candidate for a confirmation record.

### What the control keeps and the split drops

The split weights each class by `T[c]`, the league mean time per team game, so every team gets the same power play and penalty kill time.
The control divides all the goals of a team by all its time, so a team with more power play time keeps those goals in its rate.
The gain against `v1` is therefore not shown to come from the split, and the run does not show that the split cannot help.
#41 asks for rates by strength and expected exposure, and the exposure of each team is not built.
#57 forecasts penalty drawing and taking, which is what would set `T[c]` for a team.
A run with the class times of each team is a new hypothesis with its own pre-registration.
Every season through 2025-26 is spent for exploration of this question too.

### Reconciled games have fewer penalties

The report compares the two groups from the play-by-play.
An incomplete game has more penalties than a reconciled one in every season.
Over all seasons it also has more events with unequal skaters, but not in each season: from 2022-23 through 2024-25 the share is about equal or slightly lower.
The league `T[pp1]` and `T[pk1]`, and the team power play and penalty kill samples, therefore lean toward games with fewer penalties.
The split gives every team the same class times, so the lean is not expected to change the comparison between teams much in this run.
That was not tested, and a shared `T[pp1]` that is too low still scales the differences between teams.
#57 MUST NOT take class times or penalty rates from reconciled games alone.

### The level of the strength forecast

In the primary seasons `strength` forecasts more goals than were scored, and more than `aggregate`.
The cause is its longer window: the one-class control with the same window forecasts more than `strength` does.
A long window carries the higher scoring of 2022-23 into later seasons.
The empty-net classes at the league rate are not the cause, because the league level is below the observed one.
This check was a one-time run after the review, with no change to any registered setting.

The playing time rule, the fallback limit, and the extra coverage counts came from the review of the code, after the first scores.
The rule and the limit leave every number of the first run unchanged.

## Code

- `game_model/strength_classes.py`: the classes and the totals of a game.
- `game_model/strength_rates.py`: the league values, the shrunk rates, the matched forecast, and the fallback.
- `store/strength_reads.py`: the totals of the reconciled games.
- `store/strength_balance.py`: the penalties of reconciled against incomplete games.
- `backtest/strength_eval.py` and `backtest/strength_report.py`: the pre-registered evaluation.
- `scripts/research/strength_rates.py`: the report. It stands in for the `hockey-model research` command of H4, which is not built.

The report script copies three grouped views into temporary tables, because each read of such a view groups its whole table again.

## Tests

- A hand-made stint timeline gives the hand-computed seconds and goals of each class.
- A player shift that spans a state change splits its time between the classes.
- Swapping home and away mirrors the classes and swaps `mu_home` and `mu_away`.
- More PP seconds with the same PP goals and the same game length lowers `pp_off`.
- A team with no `pp1` time has `pp_off` equal to the league rate.
- The class times add to the mean game length.
- A team with too few games takes the v1 rates, with a note.
- A later game does not change an earlier forecast.

## Calls made

- League mean class times, so no realized penalty minute enters a pregame forecast. #57 can replace them later.
- The multiplicative match (offense times defense over the league rate), the usual form for two rates.
- Only `ev5`, `pp1`, and `pk1` get team rates. The other classes hold too little time per team to estimate.
- The empty-net classes stay apart from the strength rates and enter the forecast at the league rate, so the goal total stays complete.
- Poisson scores use the standard library. The harness asks for `scipy.stats`, but one log-density line does not justify `numpy` and `scipy` as new runtime dependencies.
