# Market gap round (#78), 2026-12-02

This note records plan steps 3 and 4 of #78.
The pre-registration was committed (`306ea33`) before the joint test ran.
The result was added afterwards, and the pre-registration did not change.

## Summary

- The joint test is **inconclusive**.
  On 2025-26 the candidate scores 0.6894 against 0.6903 for the live model: a difference of -0.0009, with a 90% interval of -0.0036 to +0.0013.
- The candidates do not close the market gap.
  Over 2022-26 the difference is -0.0001 (-0.0014, +0.0011) on 5,248 games, so a gain above about 0.0014 is unlikely.
  That is about one sixth of the 0.0085 gap of 2025-26.
  This reading was not pre-registered.
- No single change has an interval below zero either, so this round gives no feature for a confirmation record.
- The market comparison is now a required step of the protocol, and its scorer script is in no repository.
- #78 stays open.
  Its two closing conditions are a pass of the blend gate or an owner decision to stop, and neither has happened.

## Plan step 3: the market comparison

The market comparison is now a required step of every confirmation look.
The steps are in [promotion-bar.md](../design/promotion-bar.md#market-comparison-required-step).

The scorer is `nhl/score_rick.py` in the own workspace of the reviewer (Vince), and it is in no repository (PR #411).
It made the DraftKings table of the [backtest report](../backtest/2026-11-nhl-game-model.md).
A search of phaedrus1992/sportsbettr at `f328fb0` on 2026-12-02 found no such script.
The script belongs in sportsbettr, and it has to be committed there before the first confirmation look.
`harness/nhl_bet_time_study.py` in sportsbettr (#1420) is a different tool: it scores archived reports against Kalshi quotes.

## Owner questions

### (a) Is the target to beat DraftKings, or to match it?

Beat it.
The owner answered this on 2026-11-03 in #78.
The model does not match the line yet: on 1,286 matched games of 2025-26 it was worse by 0.0085, with a 95% interval of +0.0035 to +0.0140.

### (b) Does a model that only matches DraftKings help sportsbettr?

A match in log loss does not answer this.
A model helps when it adds information to the price that the bet trades on, which is what the blend gate measures.
In 2024-25 the model was level with the line (+0.0029, 95% interval -0.0032 to +0.0091), and the blend gate still failed, with a model weight of +0.15 and a 95% interval of -0.51 to +0.85.
So a model that only matches the line has no shown use as a second opinion.

sportsbettr trades on Kalshi, and no result yet says that Kalshi is softer than DraftKings.
The one early read of sportsbettr (`docs/findings/nhl-exploratory-blend.md`, 89 games) has an interval that spans zero, so it decides nothing.
The test that can decide is sportsbettr#1420.

### (c) Which regular season is untouched for the next test?

The 2026-27 regular season (#38).
2024-25 and 2025-26 are spent.
On 2026-12-02, 441 of its games were final, and 215 of those start after 2026-10-31, the cutoff of record 0002.
At the rate so far, record 0002 reaches its 1,000 games late in March 2027.

Two facts limit what "untouched" means here.

1. While a later spending record is registered, `experiments run` refuses record 0002.
   The block becomes permanent once that record has run, because a record with a result cannot be withdrawn and the cutoff of record 0002 is frozen.
   A consumer record spends games too, so a registry entry for the sportsbettr#1420 look with a 2026-27 game after 2026-10-31 blocks record 0002 in the same way.
   A check against the real store on 2026-12-02, with a trial record cut off on 2026-11-30, gave that refusal for 209 games.
   The owner has to choose for both the next round and #1420: run record 0002 first, or withdraw it.
   If record 0002 runs first, the 2026-27 regular season has little room left for a second look.
2. The sportsbettr read in (b) used 89 games of 2026-27.
   The registry here holds no record of that look.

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

## Plan step 4: the result

The run used the code of `306ea33` and the owner's store as read on 2026-12-02.
It read no season after 2025-26.
A review then added guards and input counts to the scripts (`1fb10da`).
A second run of that code on the same store gave identical settings, comparisons, and per-game file.
The full output, with every grid score, is in [2026-12-02-market-gap-round.json](2026-12-02-market-gap-round.json).
The per-game file is not committed.
It is `~/.cache/hockey-model/results/market-gap/games.csv` on the owner's machine, with SHA-256 `a6621251d924e2a01d839823298975475308ba1888d34c032e595bf637b8d304`.

### Settings that the tuning seasons chose

| Setting | Chosen |
| --- | --- |
| `xg_decay` half-life | 20 games |
| `xg_decay` prior | 60 expected goals (the end of the grid) |
| Rating ridge | 16 (the end of the grid) |
| Rating half-life | 120 days |
| Goalie prior mean, first season | -0.105 goals saved per expected goal |
| Goalie prior mean, other goalies | -0.026 |
| Goalie prior strength | 259 expected goals |
| Goalie half-life | 365 days |

Two settings sit at the end of their grid.
The scores near them are almost flat, and the grid was not widened after the run.

### Limits found after the run

These add to the limits of the pre-registration, which is unchanged.

1. The pre-registration says that a value reads only games that were over at the start of its game.
   The actual-starter run has one exception: it takes the starter from the boxscore of the game itself.
   The #38 protocol decides on that run.
   The row "Joint, starters guessed" is the one without that knowledge.
2. The store holds no goalie row for any playoff game (996 of 996), and none for 6 of 13,512 regular season games.
   `goalie_eb`, its prior, and the library feature `goalie_gsax` therefore see regular season work only.
3. A missing value is not always the neutral 0.
   A team with no history gets the share one half and no rating strength, and a goalie with no history gets the first-season prior.
   In 2025-26 the actual run had 8 starts by a goalie with no history, no team side without history, and no missing starter.
   The counts of every season are in the JSON, under `input_coverage`.

### Difference of the mean log loss, candidate minus live model

A value below zero favors the candidate.
Each cell holds the difference, then the 90% interval.

| Candidate | 2025-26 (1,312 games), primary | 2024-25 (1,312) | 2024-26 (2,624) | 2022-26 (5,248) |
| --- | --- | --- | --- | --- |
| **Joint** | -0.0009 (-0.0036, +0.0013) | -0.0003 (-0.0025, +0.0022) | -0.0006 (-0.0023, +0.0011) | -0.0001 (-0.0014, +0.0011) |
| Joint, starters guessed | -0.0006 (-0.0031, +0.0014) | +0.0009 (-0.0013, +0.0030) | +0.0001 (-0.0014, +0.0017) | -0.0001 (-0.0014, +0.0011) |
| Recency only (#39) | -0.0011 (-0.0034, +0.0009) | +0.0007 (-0.0014, +0.0028) | -0.0002 (-0.0017, +0.0014) | -0.0002 (-0.0013, +0.0010) |
| Ratings in place of `xg_form` (#43) | -0.0006 (-0.0034, +0.0016) | +0.0024 (-0.0001, +0.0051) | +0.0009 (-0.0009, +0.0028) | +0.0003 (-0.0010, +0.0016) |
| Ratings beside `xg_form` (#43) | -0.0011 (-0.0028, +0.0003) | +0.0013 (-0.0005, +0.0031) | +0.0001 (-0.0011, +0.0013) | -0.0002 (-0.0012, +0.0008) |
| Goalie beside `xg_form` (#45) | +0.0003 (-0.0008, +0.0014) | -0.0008 (-0.0015, +0.0002) | -0.0002 (-0.0009, +0.0005) | +0.0002 (-0.0003, +0.0006) |

For scale, the live model beats the Elo by 0.0121 on 2025-26 (-0.0171, -0.0075).

### Reading

1. By the decision rule, the joint candidate is inconclusive.
   It is not a pass, and it is not shown to be worse.
2. The point gain on 2025-26 is 0.0009, about one ninth of the 0.0085 gap to the DraftKings line.
   The two numbers come from different game sets (1,312 games here, 1,286 matched games there), so the share is only a size guide.
3. The gain does not repeat.
   Over four seasons, all after the tuning seasons, the joint difference is -0.0001.
4. No ordering of the candidates is supported.
   Every single change has an interval that spans zero in both seasons, so an order that flips between seasons is what noise looks like.
5. The candidates add little to what the live model holds, and they do not close the market gap.
   The 2022-26 interval puts the gain at no more than about 0.0014.
   Three limits apply: this reading was not pre-registered, the 0.0085 gap is itself uncertain (95% interval +0.0035 to +0.0140), and 2024-25 had a smaller gap (+0.0029).
   Why the candidates add little is not tested.

No DraftKings score exists for these runs, because the scorer is not in a repository.

### What this means for the next step

`docs/design/next-model-round.md` takes a feature into a confirmation record only when its exploration interval lies below zero.
None of #39, #43, and #45 meets that rule, so the recommendation is to register no record from this round.
The three issues stay open for the owner to close or to keep.

The owner decides whether to go on.
If the work goes on, the better bet is an input that the model does not have at all, such as the players who are out (#8) or strength-state rates (#41).
That is a judgment, and no test here supports it.
Stopping is also a sound choice: the model stays a research model.
