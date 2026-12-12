# The per-game model report (#443)

Issue #443: "Publish a per-game model report (win, goalie, player) for many consumers".

Status: approved by the owner on 2026-12-04.
#452 builds version 1, and #453 publishes it.

## Problem

hockey-model publishes the daily report, and it holds a win chance for each game.
The daily report drops the expected goals that the model computes, and it holds no goalie or player number.
It also had code for a `pbp-<season>` release of events, rosters, and stints, which gave consumers raw data and left the modeling to them (removed in #451).
hockey-model should do the calculation ahead of time and publish the result.

## Goals and non-goals

Goals:

1. Publish, for each game and before puck drop, the numbers that a person decides with.
2. Carry the uncertainty of each number.
3. Keep each published number unchanged, so a replay reads what a consumer saw.
4. Serve consumers beyond the first two.

Non-goals:

- Event rows, per-event rosters, and shift or stint tables. They stay in the store.
- Market prices, picks, lineups, or advice.
- In-play numbers.
- Joint draws across players or games (#441, #83).

## What hockey-model publishes

hockey-model publishes forecasts, and derived per-game summary stats.
A derived per-game summary stat is a number that hockey-model computes from source data for a game, such as Corsi (the count of all shot attempts).
hockey-model publishes such a stat when it computes the stat as a feature for consumers or for its own models.
Corsi and expected goals by strength state qualify.
A stat does not need a model that reads it first, because no consumer can use a stat before hockey-model publishes it.

It does not publish event-level rows, per-event rosters, or shift and stint tables.

## What exists today

Paths are in hockey-model at `7af668e`.

### The daily report

- Each game carries the teams, the start, `home_win`, `away_win`, `made_after_start`, `missing`, `degraded_inputs`, `training`, and `win_interval` (`src/hockey_model/daily_report.py:171-202`, `src/hockey_model/daily_report.schema.json:83-158`).
- The model computes a goal projection for each side (`src/hockey_model/game_model/nhl_model.py:231-232`), and the daily report does not write it (`src/hockey_model/daily_report.py:193-202`).
- The win interval holds model uncertainty only (`src/hockey_model/game_model/win_interval.py:1-5`).
- `reports-DATE` holds one immutable file set for each build, an index, and a mutable alias (`docs/design/report-contract.md:12-14`).
- After the first puck drop of the day, the publish step drops a build whose inputs changed (`scripts/publish-daily-report.sh:197-204`). A goalie news item for a late game is therefore lost.
- The release does not hold the forecast export or its snapshot, so a daily report cannot be replayed (`docs/design/artifact-provenance.md:116-118`, #427).

### The store and the models

| Item | State | Source |
| --- | --- | --- |
| Win chance with interval | computed and published | `src/hockey_model/game_model/nhl_model.py:209-238` |
| Features `xg_form`, `goalie_gsax`, `rest`, and the Elo rating | computed, not published | `src/hockey_model/game_model/features.py:27`, `:238-268` |
| Expected goals for each side | computed, not published. It is the mean of recent form, with a Poisson interval that has no calibration test. It is not tied to the win chance | `src/hockey_model/game_model/nhl_model.py:166-192`, #52 |
| One starter for each team, with `confirmed`, `likely`, or `unknown` | resolved inside the feature build, and not part of the prediction output. No start chance | `src/hockey_model/game_model/goalies.py:210`, `:254`, `src/hockey_model/game.py:15-29` |
| Expected goals and shot attempts of a team game, and expected goals against of a goalie game | read from MoneyPuck. No own shot model | `src/hockey_model/store/schema.sql:65-93` |
| Time on ice, goals, and assists of a skater game | stored | `src/hockey_model/store/schema.sql:44-53` |
| Events, shifts, stints, and the strength of a stint | stored | `src/hockey_model/store/schema.sql:199-314`, `src/hockey_model/reconcile_toi.py:149` |
| Team rates by strength | research only. The test did not support them | `docs/design/strength-rates.md:126-133` |
| Corsi or Fenwick | no code | none |
| Score distributions | designed, not built | `docs/design/predictive-distributions.md`, #52 |
| Player forecasts | designed, not built | `docs/design/player-forecasts.md`, #53 |
| Skater ice time | built after `7af668e`, not published | `src/hockey_model/player_model/exposure.py`, `docs/design/toi-forecast.md`, #55 |
| Outcome capabilities and shared draws | designed, not built | `docs/design/outcome-contracts.md:9-20`, #83 |

### What the first consumers need

Two consumers come first, and both are private.

A betting consumer needs:

- one home win chance for each game before puck drop, and then the goalie risk;
- a time of issue that the producer cannot set, so a replay is honest;
- a model version that changes only with the model specification, because a consumer can fit its own parameters to one version;
- a flag for a degraded input, and for a game inside the training data;
- the daily report unchanged until it moves to the model report.

A fantasy consumer needs:

| Need | Model report part |
| --- | --- |
| Per-game skater rates and ice time | `skaters[].stats`, `skaters[].toi` |
| Per-game goalie rates and a start chance | `goalies[].forecast`, `start_probability` |
| Numbers already scaled to the opponent | every forecast, with #439 |
| The win chance behind a goalie win | `team_win_if_starts` |
| Joint draws of a matchup | none. See #441 |
| Totals over a week or a season | none. A model report holds one game day (#431) |

## Approaches

| | Approach | For | Against |
| --- | --- | --- | --- |
| A | Add the fields to `report-DATE.json` | A reader of the daily report takes them with a small change | The daily report stops after the first puck drop. It has a mutable alias. Player rows would make the daily report and its Markdown copy large |
| B | One model report asset for each build, in its own `model-reports-DATE` release | Its own schema, gate, and version. The daily report does not change | Every consumer needs a new reader |
| C | Separate game, goalie, and player assets, as #431 sketches | A consumer downloads only its part | A consumer must join files of one build, and a publish that fails halfway leaves a part of a build |
| D | Extend the forecast export (`src/hockey_model/forecast/export.py`) | It has a content hash and a write-once file | It is a replay record with a snapshot of input rows, made for one `as_of`, and not a consumer contract with a rule for each game |

**Choice: B.**
The build reuses `content_sha256` and `write_once` of `src/hockey_model/forecast/files.py` where they fit.
The model report needs a publish rule for each game, and the daily report has one rule for each day.

## The model report

[model_report.schema.json](../../src/hockey_model/model_report.schema.json) is the shape. It ships in the wheel.
`additionalProperties` is false at every object level, so a new field changes the schema.
The version rules are those of [report-contract.md](report-contract.md).

One file holds the games of one build of one Eastern game day.
Each entry of `games` is keyed by `game_id`.
All times are UTC.
All player ids are NHL ids.
A goalie or skater with no NHL id is left out, and a `no_nhl_id` entry of `missing` names the team.
`position` is the NHL code `C`, `L`, `R`, or `D`.

### Absent and null

- An absent block is a block that the producer does not make yet.
- A null block is a block that the producer makes but cannot give for this game. `missing` or `skipped` says why.
- A value that is not known is never replaced by 0, or by any other stand-in without a flag.
- `win` is null only in a skipped game, and a skipped game has a null `win`.

`missing` has three kinds that the daily report does not have.
`no_nhl_id` names a player who is left out.
`league_default` marks a value that the league average replaced, such as the expected goals of a team with no earlier game.
The expected goals of one side read both teams, so one team with no earlier game puts the league average on both sides, and each team gets the entry.
`block_unavailable` names, in its note, a block that is null in a game that is not skipped.
It also names `win.interval` when the fit has no coefficient uncertainty.
A team with no earlier game also gets a `league_default` entry for `inputs.elo_logit`, because its rating is the start rating.
A `goalie_conflict` entry also says that the newest read of a source no longer gives the goalie that the model used.
A read that names no goalie counts as one that no longer gives it (#475).
A note longer than 500 characters is cut.

`state` stays in the entry, so a consumer reads it, and it is out of `content_sha256`.
A game that moves from `FUT` to its pre-game state therefore adds no build (#478).

Version 1 makes `win`, `expected_goals`, `inputs`, and `goalies`, so the schema requires them. A lost block therefore fails the check.
A block that arrives later is optional in the schema, so it does not raise `schema_version`.
`inputs.features` is empty for a fit of the Elo alone, because that model reads no feature.

### Models

`models` names each component model apart: `win`, `score`, `goalie`, and `player`.
Each has its own `version`, `fit_sha256`, `code_sha`, `artifact_id`, and `features`.
A new player model therefore does not change `models.win.version`, which a consumer can bind to.
`models.win.version` follows `src/hockey_model/model_version.py:23-36`, and equals `model.version` of a daily report of the same run.

### Fields and units

| Field | Unit | Meaning |
| --- | --- | --- |
| `season`, `game_type` | | The NHL season, and 2 for the regular season or 3 for the playoffs. A backtest filters on them |
| `as_of` | instant | The inputs are those known at this time. It is the build time, or the start for a late build |
| `made_after_start` | boolean | The build ran at or after the start |
| `content_sha256` | hex | The hash of the game entry without `content_sha256`, `as_of`, `state`, and each goalie `read_at`, with the age in a stale-source note removed, by `json_sha256` (`src/hockey_model/json_hash.py`) |
| `win.home`, `win.away` | probability | The full game, overtime and shootout included |
| `win.interval` | probability | Model uncertainty only, at `level` |
| `expected_goals` | goals | The mean for each side. `basis` is `recent_form` today and `score_model` after #52 |
| `inputs` | model units | The Elo log-odds and each feature value that the win model read |
| `team_context` | rates | A later block. Derived stats of each team over its newest `window_games` games before this one. See "Later blocks: team context" |
| `score.regulation_result` | probability | Home, draw, and away after 60 minutes |
| `score.regulation`, `score.final` | goals | Distributions of each side, the total, and the margin (home minus away). `final` counts one goal for a shootout win, as in `docs/design/outcome-contracts.md` |
| `goalies.home[]`, `goalies.away[]` | | Each candidate to start. An empty list has an entry in `missing` that says why |
| `source`, `read_at` | | The source of the status, and the time of the first read of the unbroken run of reads of that source that gave this goalie and `status`. A later read of the same value does not move it, and a change and a change back starts a new run. A read that names no goalie ends the run, because the store keeps it as a read (#475). A confirmed start keeps the time of the first confirmed read. A `model_guess` has a null `read_at`, because no source was read |
| `start_probability` | probability | Null for every candidate until a start model exists. Then the values of one team sum to 1, or to less when a `no_nhl_id` candidate is left out. They are never scaled up to hide that candidate |
| `team_win_if_starts` | probability | The win chance of his team when he starts, over the candidates of the other team |
| `forecast.shots_against`, `saves`, `goals_against` | count | Distributions, when he starts |
| `forecast.save_probability` | probability | The chance that he saves one shot on goal |
| `forecast.shutout` | probability | A full-game shutout by this goalie |
| `forecast.toi`, `skaters[].toi` | seconds | Mean and standard deviation. `ev`, `pp`, and `sh` are the strength states |
| `skaters[].dress_probability` | probability | The chance that the player plays the game |
| `skaters[].stats` | count | One distribution for each stat, for this opponent and venue, when the player dresses |

### The score day

`score_day` names the newest good read of the score day before the build, or null when no read of it worked.
A build of a day that nobody read has no game, and without this block it looks like a day with no game (#473).
The daily report writes the same block, so one rule serves both.
The publish refuses an empty build unless the block is present.

### Later blocks: team context

`team_context.home` and `team_context.away` hold the stats below.
The strength states are `ev` (even strength), `pp` (power play), and `sh` (short-handed).
Each value is a pregame summary of earlier games.

| Field | Stat | Today | Issue to file |
| --- | --- | --- | --- |
| `ev`, `pp`, `sh`: `corsi_for_per60`, `corsi_against_per60`, `fenwick_for_per60`, `fenwick_against_per60` | Corsi, and Fenwick (shot attempts that were not blocked), per 60 minutes | Not computed. MoneyPuck team totals of shot attempts for all strengths are stored | "Compute Corsi and Fenwick by strength state for each team game" |
| `ev`, `pp`, `sh`: `expected_goals_for_per60`, `expected_goals_against_per60` | Expected goals per 60 minutes | Not computed by strength. Related: #50 | "Compute expected goals by strength state for each team game" |
| `ev`, `pp`, `sh`: `seconds_per_game`, `goals_for_per60`, `goals_against_per60` | Time and goal rates by strength | Computed in research code only (#41, #426) | "Publish team time and goal rates by strength state" |
| `penalties_taken_per_game`, `penalties_drawn_per_game`, `pp_pct`, `pk_pct` | Penalties, and power-play and penalty-kill success for each chance | Penalties are counted in research code. Chances are not computed. Related: #57 | "Compute penalty and special-teams rates for each team game" |
| `faceoff_win_pct` | Share of faceoffs won | Not computed. Related: #58 | "Compute the team faceoff win rate for each game" |

### How uncertainty is carried

1. A probability of a team event has an interval where the model gives one. The win chance does today.
2. A count has its distribution (`mean`, `min`, `pmf`). The first entry also holds every smaller value, and the last entry every larger one. The chance of "at least k" is the sum of the entries from `k - min`, and it is exact only when `min < k <= min + length - 1`. A consumer MUST NOT read a threshold outside that range. The producer chooses the range so that each grouped end holds less than 0.001, except an end at 0 of a count.
3. A time has a mean and a standard deviation.
4. A goalie who is not confirmed is a `start_probability`, not a note. `status` stays as the evidence.
5. Each distribution is marginal. A consumer MUST NOT multiply two of them to get a joint chance (`docs/design/outcome-contracts.md:55-63`).

The entries of a `pmf` sum to 1 within 0.000001, and the publish step checks it.
The schema cannot state that rule.

## Consumer shapes

| Shape | Needs | Left out on purpose |
| --- | --- | --- |
| Winner market against a price | `win`, `win.interval`, `team_context`, `models.win.version`, `goalies` with `start_probability` and `team_win_if_starts`, `missing`, `degraded_inputs`, `training` | Prices, edges, bet size, settlement rules |
| Totals and puck line | `score.final`, `score.regulation`, `score.regulation_result`, `expected_goals`, `team_context` | Lines, prices, how a book settles |
| Player props | `skaters[].stats`, `dress_probability`, `toi`, `goalies[].forecast` | Prices, and any correlation for a parlay |
| Daily fantasy lineups | `skaters[].stats`, `toi`, `goalies[].forecast`, `start_probability` | Salaries, site scoring, lineups, correlation for a stack |
| Start/sit and streaming | `skaters[]`, `goalies[]` | League scoring, rosters, advice, and any later day (#431) |
| Survivor and pick'em pools | `win` | Later days, pick popularity, strategy |
| Season and playoff simulation | Nothing complete. `win` covers the games of the day | Future games and team ratings (#60, #61) |
| Replay and backtests | Every build, `as_of`, `models`, `content_sha256` | The input rows (#427) |

### Fields that serve more than one shape

| Field | Shapes |
| --- | --- |
| `win` | winner market, pools, season simulation, replay |
| `start_probability` | winner market, props, daily fantasy, start/sit |
| `skaters[].stats`, `skaters[].toi` | props, daily fantasy, start/sit |
| `goalies[].forecast` | props, daily fantasy, start/sit |
| `score` | totals, puck line, goalie forecasts |
| `team_context` | winner market, totals, puck line, backtests |
| `missing`, `degraded_inputs`, `training`, `models` | every shape |

### Left out for every shape

- Events, shot places, per-event rosters, shifts, and stints.
- Raw source fields and injury text.
- Line combinations and power-play units. A source reports them, and hockey-model does not derive them (#435).
- Final scores. A model report is a forecast.
- Game lines. A game line is the actual stat line that a player earned in a game that was played: goals, assists, shots, and ice time. To publish it for every player and every game copies the box scores of the NHL, and a copy is not a forecast. hockey-model publishes forecasts and derived rates only.

Game lines stay out for now, and the owner may add them back as a later result block if a consumer needs that signal.

## Play-by-play aggregates for a betting model

A betting consumer does not need the plays themselves.
It needs team aggregates of them to tune its model, ready made.

| Aggregate | Supplied by | Does hockey-model compute it today? |
| --- | --- | --- |
| Power-play and penalty-kill success of each team | `team_context`: `pp_pct`, `pk_pct` | **No.** The number of chances is not computed. Time and goals by strength are computed in research code only |
| Corsi and Fenwick of each team | `team_context`: the `corsi_*` and `fenwick_*` fields | **No.** MoneyPuck team totals of shot attempts for all strengths are stored. Nothing is computed by strength, and Fenwick is not computed |
| The goalie who starts | `goalies`, and later `start_probability` | Yes for the starter of a game. No for a start chance |
| The same team aggregates for past games, to tune on | **A new asset, not a block of the model report** | **No** |

A model report holds one game day and looks forward, so it cannot give the history that a tuning run needs.
hockey-model must add a history of team rates, with one entry for each team and past game.
Each entry holds derived rates, not events or player lines.
It is computed after the game, so it is not evidence of what was known before the game.
It needs its own design: its release, its version, and how a corrected game changes it.

**Result:** a betting consumer needs no play-by-play writer of its own once hockey-model publishes the team aggregates above and their history.
It does not publish them today.
A consumer that stops its writer before then has no source of these aggregates for new games.

## Publish and archive

### Releases and names

One release for each Eastern game day, tagged `model-reports-DATE`.
The daily report keeps its name and its `reports-DATE` release.
The daily report gives a person the win chances of one day, and the model report gives a program every model number of each game.

| Asset | Contents |
| --- | --- |
| `model-report-DATE-HHMMSSZ.json` | One build, named by its `generated_at` |
| `index-DATE.json` | Every build of the day, oldest first |

An index entry holds `file`, `sha256`, `generated_at`, `schema_version`, `code_sha`, `header_sha256`, and a `games` list.
`header_sha256` is the hash of the file without `games` and `generated_at`, so it covers `models`, `level`, `credits`, `limitations`, and `training_gaps`.
It covers `score_day` only as present or null, because the read time moves on every refresh and would publish a build each hour.
Each item of that list holds `game_id`, `content_sha256`, `as_of`, `made_after_start`, and `start_utc`.
The write job reads `start_utc` to tell whether a game that left the day had started.
The index schema is [model_report_index.schema.json](../../src/hockey_model/model_report_index.schema.json).
A release is not marked as the latest release of the repository.

No alias file with a fixed name exists.
A consumer therefore always names the build that it used.

A release per season could pass the limit of 1,000 assets, and a release per game would make about 1,400 releases a season.
A day has at most one build for each hourly run plus manual runs, far below the limit.

### Immutability and revisions

1. A published model report file is never replaced and never deleted, except under "If the NHL objects".
2. A build holds each game of the day that has not started at its build time, and each started game with no published entry.
3. A build is published when a game has no published entry, when a `content_sha256` differs from the one in the newest build, when the newest build lacks a game of this build, when a game that has not started left the game list of the day, or when `header_sha256` differs.
A game that left the day and came back is therefore new again, because the newest file says that it left.
4. A revised number is a new file. The old file stays, and the index shows both hashes.
5. A game that started gets no revised entry. No build corrects a number after puck drop.
6. A game with no entry before its start can get one late entry with `made_after_start` true.
7. A postponed game has a `skipped` note and a null `win`. When it gets a new date, it appears in the release of that date. #446 checks that the code can see a postponement.

A release that exists with no index, or that holds a report file that the index does not list, stops the publish of a build that did not see it.
The next build rebuilds the index from the files, so rules 5 and 6 read a complete record, and the write job uploads the rebuilt index.

Rule 5 means that an error found after puck drop stays in the record.
A corrected view is a restatement, and it does not go into a model report release (`docs/design/artifact-provenance.md`, "Modes").

### The late model report

The daily report workflow runs each hour, and GitHub can start a scheduled run 10 to 60 minutes late (`docs/design/daily-report-triggers.md:7`).
A goalie news item shortly before a start can therefore miss the last build.
`start_probability` carries that doubt, and `read_at` shows since when the sources gave that status.

The gate of the model report stays due until the last start of the day, not the first.
A published release whose index does not list every report file stays due after the last start too, with the reason `repair`.
No later trigger would repair it, and a failed index upload leaves such a release.

The daily report skips a run whose own numbers did not change, and it publishes nothing after the first puck drop (`scripts/daily-report.sh`, `src/hockey_model/report_gate.py`).
The model report therefore has its own gate output, its own change check, and its own completion marker.
A skip or a failure of the daily report does not skip it.
A publish that waits and is replaced loses its numbers only for a game that starts before the next build.
That game gets a late entry with `made_after_start` true, under rule 6, and the numbers of the replaced build are not published.
Any other number is made again at the next run, because that run compares its build with the release.
A build that read an index before another publish landed can call its own numbers unchanged and write no file.
The next hourly run compares with the real newest build and publishes the difference, so the stale numbers stand for one hour at most, and no number in the release is wrong.

### The workflow and its token

The model report build runs in the `build` job of `daily-report.yml`, which already holds the store.
It runs after the daily report and reads the store as the daily report refreshed it.
The daily report publish needs the `build` job, so it waits for the model build and its artifact upload.
`REPORT_BUDGET_S` does not count the model build, and the model step has its own limit of 15 minutes.
A dry run on 2026-12-11 (4 games) took 3 seconds for the model step, against 16 seconds for the daily report step (#466).
At that cost the wait is small, so the model build stays in the `build` job.
The model build moves to its own job, after `build`, when a measured build takes more than a minute, such as after the `skaters` block.
The model report publish runs in its own `publish-model-report` job.

The publish uses the built-in `github.token` with `contents: write` on one job only, as the daily report publish does (`.github/workflows/daily-report.yml:206-207`, `:225-227`).
That job is the boundary of the token, so it runs no package code and no `uv sync`.
The daily report publish does not have this boundary yet (#447).
A job with `contents: read` builds the model report, runs the checks, and writes the SHA-256 of each file and the new index entry.
The write job checks those sums, applies check 7, merges the entry into the index with `jq`, and makes the release calls.
No `PBP_RELEASE_TOKEN` secret and no other new secret is needed.
No reason for a separate token was found, because the releases are in the same repository and nothing has to start from a release event.

Its script reads the token once, unsets it, and gives it to the release calls only, as `scripts/publish-daily-report.sh:26-35` does.
The index is a read, change, and write of one asset, so one publish runs at a time for each day, in the `hockey-model-model-publish-DAY` group.
The publish job runs only for the default branch, because a published file stays: a manual run of a feature branch builds with unreviewed code and can still write a dry run artifact.
The group is not the one of the daily report publish.
GitHub keeps one waiting job for a group, so a shared group would let one publish cancel the other.

### Checks before an upload

1. The model report passes its schema, and each `pmf` sums to 1.
2. The new index entry passes the index schema.
3. A file name that the release holds with other bytes stops the run.
4. The numbers agree with each other. `home` and `away` of `win` sum to 1, and each interval holds its value. The regulation results sum to 1. A count has no negative `min` or `mean`, except `plus_minus` and a margin. Each `game_id` appears once, and `date` matches the file name.
5. Each block has its model: `score` needs `models.score`, a goalie `forecast` needs `models.goalie`, and `skaters` needs `models.player`.
6. No name or note holds a control character or a text direction character.
7. Just before the upload, the write job removes each entry with `made_after_start` false whose game has started, and publishes the rest. It also removes a late entry of a game that the index already lists, which two builds can make when one publishes between them.

The removal changes the file hash and the `games` list of the index entry, and the write job computes both again with `jq`.
The other entries keep their `content_sha256`, and `header_sha256` does not cover `games`.
A file with no entry left is not published.
A build that holds no entry because the last game left the day is different: it is published when it carries `score_day`, so the lookup rule sees that the game left.
The write job then applies rule 3 to what is left, with a `jq` compare against the newest index entry.
It publishes only when a remaining `game_id` and `content_sha256` pair is new, when `header_sha256` differs, or when a game of that entry that has not started is not in the build.
The lookup rule does not change, because a removed game started before the file exists.
A removed game with no earlier entry gets its one late entry under rule 6.

### The daily report

The daily report stays as it is, because a consumer reads it.
Its Markdown copy names the `model-reports-DATE` release on a day with games.
For one build run, `home_win` of the daily report and `win.home` of the model report are equal.
`AGENTS.md` requires that the daily report grows with each new output, so each model report step adds its line there.
`AGENTS.md` also holds data that no model feature reads out of the daily report until a feature reads it.
A `team_context` field therefore joins the daily report only then, and the model report publishes it from the start, by the publish rule above.
The end of the daily report is a later decision.

## Move a reader from the daily report

A reader of the daily report finds its numbers in the model report under the names below (#454).
The daily report does not change, so a reader can read both while it moves.

| Daily report | Model report |
| --- | --- |
| Release `reports-DATE` | Release `model-reports-DATE`, for the same game day. It is never the latest release of the repository |
| `report-DATE-HHMMSSZ.json` | `model-report-DATE-HHMMSSZ.json`. The two times differ, and no field pairs a daily build with a model build |
| `report-DATE.json` | None. "A whole day" below builds the model report's own list of the day |
| `report-DATE.md`, `report-DATE-HHMMSSZ.md`, `backtest-DATE.json`, `backtest-games-DATE.csv`, and the favorite of each game in the release notes | None |
| `index-DATE.json` | `index-DATE.json`, with the shape of `model_report_index.schema.json`. Its builds have no `fit_sha256`, `inputs_sha256`, or `model_version`. The report file has `models.win.fit_sha256` and `models.win.version` |
| `daily_report.schema.json` | `model_report.schema.json`, which has its own `schema_version` |
| `schema_version`, `date`, `generated_at`, `level`, `credits`, `training_gaps`, `limitations`, `score_day` | The same names |
| `model` | `models.win`, without `provenance` |
| `inputs_sha256` | None. Each game has a `content_sha256`, and each index entry has a `header_sha256` |
| `game_id`, `home`, `away`, `start_utc`, `state`, `skipped`, `made_after_start`, `missing`, `degraded_inputs`, `training` of a game | The same names |
| `home_win`, `away_win` | `win.home`, `win.away` |
| `win_interval` | `win.interval`, with the same four fields |

The test `test_a_daily_report_reader_finds_each_field_in_the_model_report` compares the report fields of the two builders for a seeded day.

A reader MUST also allow for these differences:

1. A skipped game has a null `win`, and not two null chances.
2. A skipped game that was built at or after its old start has `made_after_start` true. The daily report makes no prediction for it, so it says false.
3. `missing` has the kinds `no_nhl_id`, `league_default`, and `block_unavailable`.
4. The kind `league_default` marks two notes. The note "no games before this game; 3.0 goals is used" is the `xg_form` note of the daily report. A note that starts with `inputs.elo_logit:` is new, and it says nothing about expected goals.
5. A starter that a source no longer gives adds a `goalie_conflict` note, and a note longer than 500 characters is cut.
6. A later build does not hold a started game that an earlier build holds, so the newest file of a day is not a list of all its games.
7. A change of `state` alone adds no build, so `state` is the state at the time of that build.
8. After the first puck drop of the day, the daily report drops a build with new numbers, and the model report still publishes one until the last puck drop.
9. When a game leaves the day and no game that has not started is left, the model report can publish a build with an empty `games` list, and the daily report publishes nothing. An empty list is therefore not a bad download.

A missing `model-reports-DATE` release does not show that the day had no game.
For a date before the first model report, a reader reads the daily release.

### A whole day

No build of the model report lists every game of the day, as the daily `report-DATE.json` does.
A release still gives its own list of the day.
It is not a copy of `report-DATE.json`: a game that leaves or joins the day after the first puck drop is in only one of the two, and the numbers differ.
To build the list:

1. Read every build of the release.
2. For each `game_id`, take the entry of the newest build that holds it, by `generated_at`. A late entry counts.
3. For each game, let L be the newest build that holds it, and N the build after L by `generated_at`. Remove the game when N exists and its `start_utc` in L is after the `created_at` of the asset of N. It left the day.

A game with no N stays.
A game whose `start_utc` is at or before the `generated_at` of N had started, so it stays.
Between those two times the release does not say what happened.
The publish job drops a game that started after the build, and a game that left the day in that interval looks the same.
A reader keeps such a game, because a start during a publish is the usual case.
A game that leaves the day after its start gets no new build, so the list keeps it.

This list serves a reader of the current numbers.
The question of what the model said before a puck drop has its own rule, in the next section.

## "What did the model say before puck drop?"

To get the answer for game `G` at a cutoff `T`, where `T` is before the start of `G`:

1. Take the release `model-reports-DATE` of the game day, published at or before `T`.
2. Keep each model report asset whose `created_at` and `updated_at` are at or before `T`. GitHub sets these three times.
3. Keep the files whose `generated_at` is at or before `T`.
4. Of those, take the file with the newest `generated_at`, whether or not it holds `G`.
5. Require that it holds `G`, with `made_after_start` false, a null `skipped`, and a `win`.

Every build holds each game that has not started, so a newest file with no `G` means that the game left the day.
An older file MUST NOT answer for it.

If no file remains, the model said nothing at `T`.
A consumer MUST NOT use a later file instead.

The rule has three limits.

1. A failed lookup, a repository that the token cannot see, and a release that is missing are an unknown result. They do not show that the model said nothing.
2. A deleted file leaves no trace here. The rule then shows only that no surviving file holds a forecast. See #448.
3. An unchanged build is not published, so the age of the newest file does not show that the producer still runs. See #449.

`generated_at` and the hashes are claims of the producer.
They are not signatures, so the time of issue comes from GitHub (`docs/design/artifact-provenance.md:45`).
The index is rewritten on each publish, so its own times prove nothing.
A consumer that needs evidence keeps the bytes that it read, with the time that it read them.

A backtest of a date before the first model report has none.
It MUST NOT treat a later restatement as one.

## What happens to the play-by-play publish

No `pbp-<season>` release existed on 2026-12-04, so no published asset or consumer data needed a move.

#451 removed these, and did not wait for the model report:

- The commands `pbp-export`, `pbp-index`, and `pbp-publish`.
- `pbp_export.py`, `pbp_index.py`, `store_cli_pbp.py`, `store_cli_batch.py`, and the three `pbp_*.schema.json` files.
- `scripts/publish-pbp.sh`, `scripts/pbp-games.sh`, and `.github/workflows/publish-pbp.yml`.
- Their imports, parsers, and dispatch entries in `store_cli.py` and `store_cli_parsers.py`.
- Their tests, and the README section on the published play-by-play dataset.

The reason for no wait: the workflow could still publish raw rows on one manual run.
The store tables, the reconciliation, and `scripts/release-exists.sh` stay.
The issues #390, #397, and #417 have no subject after the removal.
[pbp-shift-publish.md](pbp-shift-publish.md) is superseded.

## Relation to #431

#431 delivers player data to the fantasy consumer: the schedule, the catalog, line combinations, horizon forecasts, and joint draws.
#431 records the same decision on game lines: they are not published.
The fantasy consumer keeps its own player model for now.
Its move to hockey-model waits until the model report is ready.
The model report is the pregame slice of one game day.
Where both hold a number for the same game, the same model gives it, and builds of one run MUST agree.

## Follow-up work

Existing issues that give the models:

| Model report part | Issues |
| --- | --- |
| `score`, `expected_goals` from a score model | #52, #83 |
| `start_probability`, `team_win_if_starts` | #49, #437 |
| `goalies[].forecast` | #440, #45 |
| `skaters[].toi`, `dress_probability` | #55, #436, #435 |
| `skaters[].stats` | #53, #438, #439, #432, #434 |
| Replay inputs beside a model report | #427 |

New issues to file after approval.

First, alone:

1. Remove the play-by-play publish commands, script, and workflow (done, #451).

Then two tracks start together.

Track A is for the betting consumer, which moves first:

1. Build model report version 1: `win`, `win.interval`, `expected_goals`, `inputs`, the resolved starter in `goalies`, and `content_sha256`, with the schema in the wheel.
2. Publish `model-reports-DATE`: the index and its schema, the gate that runs to the last start, and the daily report line.
3. Move the betting consumer from the daily report to the model report.
4. Add `start_probability` and `team_win_if_starts` (after #49).
5. Measure the build time of the model report once version 1 runs, because a slow build loses the games that start during it.

Track B is the player block, and it does not wait for the other blocks:

1. Add `skaters` with `toi`, goals, assists, and points (after #53 and #55). `dress_probability` stays null until #436, and more stats follow with #438.
2. Measure the size of one build before the first publish of `skaters`.

Track B builds on version 1 of Track A for its first publish.

Later:

1. Add `score` (after #52).
2. Add `goalies[].forecast` (after #440).
3. Add the `team_context` fields, one issue for each row of "Later blocks: team context".
4. Publish a history of team rates for each past game ("Play-by-play aggregates for a betting model").

The first two items of Track A need no new model.
They give a consumer the win chance until the last start, the expected goals, the model inputs, and the starter that the model used.

## The terms of the sources

The owner decision of 2026-12-04 on the NHL terms is in [pbp-shift-publish.md](pbp-shift-publish.md), "The redistribution question".
It covers model outputs and derived per-game summary stats.

### If the NHL objects

Make the repository private, or delete the published releases.

### MoneyPuck

`expected_goals` and `xg_form` come from MoneyPuck data.
The README states that MoneyPuck allows non-commercial use only and asks for credit (`README.md:344-346`).
The owner decision of 2026-12-04 also covers published values that come from MoneyPuck data.
Each model report carries the credit in `credits`.

## Questions for the owner

No question is open.
The question on the play-by-play writer of the betting consumer has its answer in "Play-by-play aggregates for a betting model": no writer is needed once hockey-model publishes the team aggregates and their history, which it does not do today.

## Calls made

- A file for each build and not for each game, so one upload publishes one consistent view.
- Whole distributions and not intervals for counts, because a threshold question needs the distribution.
- No copy of a started game into a later build, so an entry always carries the model that made it.
- One version for each component model, because a consumer can fit to the win model alone.
- Marginal values only. Joint values need shared draws, which are their own design.
