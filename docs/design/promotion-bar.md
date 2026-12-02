# Promotion bar and cohort cutoff

## Problem

A confirmation record promotes a feature when the result interval lies below zero.
A fixed interval lets a team look at the same games again and again until one look clears it.
Every confirmation record scores the games after its own cutoff, in the same open-ended seasons.
Two confirmation records therefore score overlapping games.

## Rule

`look_number` counts the looks at the confirmation games.
A confirmation record MUST set `look_number` to one more than the count of confirmation records with a lower registry number.
An exploration record does not count as a look, and the checker does not read its `look_number`.
The checker and `hockey-model experiments run` refuse a record that breaks this rule.

The promotion bar for look `k` is the interval from the `BASE_TAIL / (k * (k + 1))` percentile to the `1 - BASE_TAIL / (k * (k + 1))` percentile of the block bootstrap.
A record promotes only when the upper end of that interval lies below zero.
The names `BASE_TAIL`, `MIN_TAIL_RESAMPLES`, and `MAX_LOOKS` are in `src/hockey_model/experiments/looks.py`.

The checker recomputes the status of a confirmation record from its stored `result.interval`, with the same rule that the run uses (`status_for_interval` in `src/hockey_model/experiments/status.py`).
A record whose `status` is not the one its result earns fails the check, so a commit cannot change `rejected` to `promoted` and keep the same result.

## The schedule

The tail of look `k` is `BASE_TAIL / (k * (k + 1))`.
The tails of the first `n` looks sum to `BASE_TAIL * n / (n + 1)`, which is below `BASE_TAIL` for every `n`.
By the union bound, the chance that any look promotes a feature with no effect is therefore below `BASE_TAIL`.
The schedule needs no look count fixed before the first look, as a Bonferroni correction does.
The bound is loose, because the looks score overlapping games.
A test sums `promotion_tail_exact(k)` for every supported look with `fractions.Fraction` and asserts the limit, so float rounding cannot hide a total that is over.
The first look uses half of `BASE_TAIL`, which is stricter than the harmonic schedule (`BASE_TAIL / k`) that it replaced.
The harmonic schedule summed to `BASE_TAIL` times the `n`-th harmonic number, which is above the limit for two looks and more (#200).

A registered record counts as a look when it exists, whether or not it has run.
This counts more looks than the runs that happened, so it errs on the strict side.
Deleting a registered record that never ran fails the check when a higher confirmation record existed in the commit that deleted it, because a new record could then take its number (#291).
A deletion from before any higher record existed is allowed, so the old history stays valid.
Withdraw such a record instead (see Withdrawn records).

`MAX_LOOKS` caps the look number.
It is the last look whose tail leaves at least `MIN_TAIL_RESAMPLES` bootstrap means outside each end, at the current `BOOTSTRAP_RESAMPLES`.
A smaller tail would rest on too few resamples, and the bootstrap refuses a tail that cuts no resample.
More resamples raise the cap.
The registry has no further confirmation look past the cap: raise `BOOTSTRAP_RESAMPLES`, or run an exploration record, which cannot promote.

## Withdrawn records

A record with the status `withdrawn` never ran and never will.
It keeps its file and its place in the history, so the registry shows that the plan changed.
It spends no look, holds no result, and cannot return to another status.
The checker enforces these rules:

- A withdrawn record holds no result.
- A commit that stored the status `withdrawn` fixes it for every later commit.
- Only a registered record can be withdrawn. A record that was `inconclusive` ran and saw the games, even when it wrote no result, so its look is spent.
- A withdrawn record has no `experiments/results/<id>-games.csv`, in the working tree or in any commit, because a run writes that file.
- `hockey-model experiments run` refuses a withdrawn record of either cohort.

Withdraw a record before any later confirmation record counts it.
A later record sets its `look_number` from the records before it, and `look_number` is frozen.
Withdrawing an earlier record afterwards fails the look check of the later record, and the withdrawal cannot be undone.
The look message names the withdrawn records, so the cause is visible.
Run `hockey-model experiments check` before the commit that withdraws a record.

The checker cannot tell a record withdrawn before it ran from a run that was reverted before the commit and left no file.
That limit is the cost of a manual commit after a run.

Record 0001 was withdrawn when the schedule changed from harmonic to summable, and record 0002 replaces it as look 1 with the summable bar.
Only `status` changed in 0001, so its frozen fields still match its registration commit.

A JSON file in the registry whose name is not a record id (`NNNN-slug.json`) is an error, because the look count would skip it.

## Options not taken

- Refuse a second record on overlapping games.
  This blocks a legitimate second hypothesis on the same season.
- A fixed stricter bar for every later look.
  It does not grow with the look count.
- Alpha spending with a different weight for each look.
  It needs a plan for the total number of looks before the first look.

## Cutoff

`data_cutoff` means "data through this day".
The day is an Eastern game day, as in `game_day.py`.
The candidate may have used any game of that game day.
The cohort holds the games that start after the last microsecond of that game day.
A cutoff before the first confirmation season moves the first scored season to `CONFIRMATION_START`.
The run payload then carries a note that names the cutoff and the season.

## Spend rule

The games of a confirmation look become exploration data after the look.
The next confirmation test uses only games that start after the cutoff of the previous test (#38).

A registered confirmation record or consumer record sets the floor (`spent_floor` in `src/hockey_model/experiments/spend.py`).
The floor is the latest game start that any record of either kind reads, over the records that are not withdrawn.
On a confirmation record that start is its `data_cutoff`.
On a consumer record `data_cutoff` is the cutoff of the training data behind the forecasts, and the game manifest names the games the look scores, which run later.
The floor of a consumer record is therefore the later of its cutoff and the last start in its manifest (`spends_through`).
An exploration record sets no floor, because it reads seasons that are already spent.
A withdrawn record sets no floor, because it never reads its games.

A confirmation run scores the games after the later of its own cutoff and the floor.
It refuses when its own cohort holds a game that starts at or before the floor, because another registered record already reads that game.
The message names the day and asks for a later `data_cutoff`.
The test proves it (`tests/test_experiments/test_consumer.py`).

## Consumer records

A consumer look is a confirmation test that another repository runs.
For example, `phaedrus1992/sportsbettr#1420` scores archived hockey-model forecasts against market prices.
No market price enters hockey-model, so the record holds hashes and a link, and no per-game CSV.

The `consumer` kind holds these fields in place of the confirmation fields:

| Field | Meaning |
| --- | --- |
| `consumer.repository` | The repository that runs the look, as `owner/name`. |
| `consumer.issue` | The issue or pull request that states the protocol. |
| `consumer.protocol` | The frozen protocol text, and its `protocol_sha256`. |
| `consumer.game_manifest` | The games the look reads, and their `game_manifest_sha256`. |
| `model_version` | The model version that wrote the forecasts the look scores. |

Each line of the game manifest is `<model_version> <game_id> <ISO start>`.
The check refuses a line of another model version, because the look scores one model build.
The check also refuses a start that is not a real UTC date and time, and a game id that another line already names.
The check refuses a game that starts at or before `data_cutoff`, because the model trained on the games of that day and a look scores only games the model never read.
The check refuses a manifest that names fewer than 1,000 games, because #38 keeps its confirmation minimum for this protocol, and a smaller slice is exploration rather than a confirmation look.
The check refuses a manifest whose text does not match its hash, a protocol whose text does not match its hash, and an issue in another repository.
The issue and the result link MUST name a path inside the consumer repository, so a path that steps up a level with `..` or with `%2e%2e` is refused.

A consumer look spends games and spends no look, because it does not promote a hockey-model feature.
The checker does not count it in `look_number`, and `MAX_LOOKS` does not bound it.
It holds no `baseline`, no `primary_metric`, and no `candidate_features`.

Every field except `status` and `result` is frozen at registration, as for a confirmation record.
A consumer record states its result beside `promoted`, `rejected`, or `inconclusive`: a `ConsumerResult`, which is a `link` and a `sha256`.
The link MUST be in the consumer repository, because the other repository writes the report.
`promoted` means the forecast added value to the price, and `rejected` means it did not.
`inconclusive` means the other repository's interval was wider than the effect the protocol expects, so it could not tell.
A registered or withdrawn consumer record holds no result.
The checker cannot recompute that status, because the interval lives in the other repository.
`hockey-model experiments run` refuses a consumer record and names the repository that runs it.
A result of the games shape is refused on a consumer record, and a result of the consumer shape is refused on every other cohort, so the result shape matches the kind of its record.

## Market comparison (required step)

Every confirmation look includes a market comparison (#38 rule 5, #78 plan step 3).
The look is not complete until #78 holds that comparison.
The checker does not enforce this step, because hockey-model reads no price data.
A `promoted` record therefore says that the log loss rule passed, and it says nothing about the market.

Do these steps for each look:

1. Run `hockey-model experiments run <id> --games-out games.csv`.
2. Outside this repository, match each regular season game of the file to the DraftKings moneyline, and remove the vig in proportion (the multiplicative method).
   The line of a game is the last snapshot before puck drop, among the snapshots of the same date whose start time is within 90 minutes of the game.
   It is not always the closing line, so report when the snapshots were taken.
3. On the matched games, report the log loss of the line, of the candidate, and of the Elo, and the paired difference of candidate minus line.
4. Apply the blend gate: fit `home_won ~ a + b * logit(market) + c * logit(model)`.
   The gate passes only when the interval of `c` lies fully above zero.
5. Record on #78 the scorer repository and commit, the vig method, the snapshot times, the matched and excluded game counts, and the result.

Each interval of this comparison is a 95% interval (2.5th to 97.5th percentile).
The bootstrap uses blocks of 16 games in start order and at least 2,000 draws.
This is the level of the 2026-11 comparison, and it does not follow the look schedule.

The owner target is to beat the market.
The bar for a bet is the blend gate against the market that the bet trades on, which is Kalshi (phaedrus1992/sportsbettr#1420).
The DraftKings comparison is the cross-check.

### Where the scorer lives

The scorer is `nhl/score_rick.py` in the own workspace of the reviewer (Vince), and it is in no repository (PR #411).
It made the DraftKings table in [the backtest report](../backtest/2026-11-nhl-game-model.md).
A search of phaedrus1992/sportsbettr at `f328fb0` on 2026-12-02 found no such script.
The scorer belongs in phaedrus1992/sportsbettr, and it MUST be committed there before the first confirmation look.
Record its path here when it is committed.

The committed market study of that repository is `harness/nhl_bet_time_study.py` (#1420).
It scores archived published reports against Kalshi quotes.
It does not score a `--games-out` file against DraftKings.

## Power rule
A run is inconclusive when the half-width of its interval is above the absolute `expected_effect`, even when the upper end lies below zero.
A later look uses a smaller tail, so its interval is wider.
A later look is therefore held to a stricter power bar than the first look.
This follows from the rule and is not a separate choice.

## Interval ends

The two ends of the bootstrap interval leave the same count of resampled means outside.
Before this change the upper end left one fewer, so the interval was one rank narrower at the promoted end.
The upper end moved by one rank, so a recorded interval from an earlier run can differ by one resample from a rerun.

## Cohort size check

`min_games` is checked twice.
Before the run, the cohort count must reach `min_games`.
After the run, the games that the model run scored must equal that cohort count.
A run that scored a different count fails before it writes any file, so the look stays unspent.
A run with no interval fails the same way.
A run with a swapped or zero-width interval fails the same way, and the message names the record and the scores to check.
The `experiments check` command keeps its own message, because its fix is a correction of the stored result.
