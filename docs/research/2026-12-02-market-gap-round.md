# Market gap round (#78), 2026-12-02

This note records plan steps 3 and 4 of #78.
The pre-registration below is committed before the joint test runs.
The result of the test is added afterwards, and the pre-registration does not change.

## Pre-registration

### Status of the test

The test is exploratory.
It reads no 2026-27 game, so it spends nothing of the confirmation cohort of #38.
The cohort held 441 final games on 2026-12-02, and a confirmation test needs 1,000.
The seasons 2024-25 and 2025-26 are already spent, and the backtest report already scored them.
No result of this test can promote a feature.

The test has no record in `experiments/`.
The registry accepts only features that the library builds, and the three candidates here live in research scripts.

### Ranking before the run

The ranking is by the likely gain on the 2025-26 gap, which was +0.0085 log loss against the DraftKings line.
It is a judgment made before the run.

| Rank | Issue | Candidate | Reason | In the joint test |
| --- | --- | --- | --- | --- |
| 1 | #43 | Opponent-adjusted team ratings | It corrects the main input for the strength of the opponent | Yes |
| 2 | #39 | Recency weights and shrinkage in place of the 10-game window | It changes the main input, and it carries history across seasons | Yes |
| 3 | #45 | Goalie rate shrunk by exposure | The goalie input is vetoed today, and one outside test found no gain | Yes |
| 4 | #49 | Uncertainty of an unknown starter | It changes only a forecast made before the starter is known | No: it needs #45 |
| 5 | #46 | Team defense inside goalie estimates | It is a check on a goalie estimate, not a new input | No: it needs #45 |
| 6 | #42 | League scoring environment | It moves goal totals more than the winner | No |
| 7 | #44 | Separate playoff calibration | The gap is measured on the regular season | No |

### Hypothesis

A model that reads `xg_decay`, `rating_xg`, `goalie_eb`, and `rest` scores a lower log loss than the live model, which reads `xg_form` and `rest`.
Both models also read the Elo.

### Candidates

1. `xg_decay` (#39): the share of expected goals for, with weight `0.5 ** (games_ago / half_life)` and a prior of `prior_xg` expected goals at one half.
2. `rating_xg` (#43): a ridge Poisson fit of team expected goals on offense, defense, and home ice, refit each week, with an age half-life in days.
   The value is the home minus away log rate, without the home term.
3. `goalie_eb` (#45): the posterior mean of goals saved above expected per expected goal faced, with one prior for a goalie in a first season and one for every other goalie.

A missing value is 0, the neutral value.
Every value reads only games that were over at the start of its own game.

### Settings, chosen on 2016-17 through 2021-22 only

| Setting | Grid | Chosen by |
| --- | --- | --- |
| `xg_decay` half-life, in games | 5, 10, 20, 40, 80 | Walk-forward winner log loss |
| `xg_decay` prior, in expected goals | 0, 10, 30, 60 | Walk-forward winner log loss |
| Rating ridge | 1, 4, 16 | Poisson log score of team goals |
| Rating half-life, in days | 60, 120, 240 | Poisson log score of team goals |
| Goalie prior means and strength | Fit | Maximum likelihood on goalie seasons |
| Goalie half-life, in days | none, 365, 730 | Likelihood of the next season of each goalie |

### Scoring

- The fit is the logistic fit of the library.
  A fit before each scored season reads every earlier season from 2015-16.
- The scored games are regular season games.
- The metric is the paired difference of the mean log loss, candidate minus reference.
- The interval is the 5th to 95th percentile of the block bootstrap of the library.
- The primary comparison is the joint candidate against the reference on 2025-26.

### Decision rule

- The joint candidate passes exploration when the upper end of the primary interval is below zero.
- It is rejected when the lower end is above zero.
- Otherwise it is inconclusive.

The other comparisons are descriptive.
They are the joint candidate on 2024-25, 2024-26, and 2022-26, the joint guess run, and these single changes: recency only, ratings in place of `xg_form`, ratings beside `xg_form`, and the goalie beside `xg_form`.

### Known limits, stated before the run

1. MoneyPuck trained its expected-goals model on games that can include the scored seasons (#77).
2. The per-game values use today's store rows, not the rows as they stood on each game day (#36).
3. The goalie exposure is expected goals faced, because the store holds no shot count for a goalie.
4. The actual-starter run knows who started, which a bettor does not always know.

### How to run it

```bash
uv run python3 scripts/research/market_gap_round.py \
    --db ~/.cache/hockey-model/real.db --out-dir ~/.cache/hockey-model/results/market-gap --workers 4
```
