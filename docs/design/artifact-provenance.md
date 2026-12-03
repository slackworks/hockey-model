# Artifact provenance and frozen forecasts (#36)

## Problem

A prediction named its fit by a row id of one local store.
Nothing named the data that the fit trained on, the definition of each feature, or the rows that the prediction read.
A later source correction or a later fit changed the answer for an old `as_of`.

## Choice

1. A fit saves its provenance in the same transaction as its weights, inside the `weights` JSON of `model_fits`. The schema version does not change.
2. A forecast export is a file. It embeds the fit, and it names a content-addressed snapshot file that holds the input rows. A replay needs the two files and no store.
3. The store gets no new table.

## Fit provenance

| Field | Content |
| --- | --- |
| `basis` | The definition of each feature, in feature order: source table, window, season rule, as-of rule. It also holds the Elo constants, the burn-in season, the result delay, the starter window, and `model_version`. |
| `hyperparameters` | The L2 penalty, the iteration limit, the gradient tolerance, and the Elo constants. |
| `training` | The first and last season, the game cutoff, the game count, a hash of the game ids, and one hash for each input table. |
| `sources` | The store at fit time, not a list of the inputs of the fit. For each source: the observation count, the count with no stored bytes, and a hash of the payload hashes, with fetches after the training cutoff. |
| `code_revision` | `GITHUB_SHA`, or null when the run names no commit. |
| `package_version` | The installed version. |
| `parents` | The ids of the artifacts that the fit came from: the hash of the training input hashes. |

`artifact_id` is the SHA-256 of the whole saved record: the features in order, the season cutoff, the weights, the diagnostics, and the provenance.
It holds no save time, so two fits of the same inputs and the same source reads by the same code have one id.
A new fetch of unchanged bytes changes the source counts, so it gives a new id.

`load_fit` computes the id again and refuses a row that differs.
It also refuses a fit whose `basis` differs from the basis of the running code.
The basis check covers the case that a feature keeps its name and changes its meaning.
A change of a feature formula still needs a bump of `SPEC_REVISION`, which `tests/game_model/test_feature_pin.py` enforces.

A fit that was saved before this change has no provenance.
It loads, and every output labels it `legacy`.
No hash is made up for data that the store did not keep.

## Cycles and missing parents

Each id is a hash of content that includes the parent ids.
A cycle would need an id that is part of its own input, so a file with a cycle cannot pass the id check.
A replay refuses a missing snapshot file and a snapshot whose hash differs.
The hashes find an accidental change. A person who edits a file can compute them again, so authenticity and the time of issue come from the place that publishes the file.

## Snapshot

A snapshot holds the rows of the tables that a prediction reads: `games`, `players`, `goalie_games`, `mp_team_games`, `mp_goalie_games`, `starter_reads`, `injury_reads`, and `source_reads`.
For a table with many reads of one key, it keeps the rows that the views select.
It keeps the starter reads of the predicted games only.
It keeps the rows in row order, because two readers break a tie by row order.
A test fails when a prediction reads a table that the snapshot does not hold.

The replay loads the rows into an empty store in memory and runs the same model code.

## Modes

| Mode | Rows | `as_of` | Meaning |
| --- | --- | --- | --- |
| `archived` | The rows of now | The time of the export | A forecast as issued. A game that already started is left out and named. |
| `strict` | The rows fetched at or before `as_of` | A past time | What this store held then. |
| `restatement` | The rows of now | A past time or now | What the current data and the chosen fit say. It is exploratory. |

Each mode has its own directory, and a file is never replaced.
A restated forecast is a new record beside the archived one.

A `strict` export fails when the evidence is not there:

1. The fit was saved after `as_of`.
2. A predicted game was first read after `as_of`.
3. A final game, a goalie line, or a MoneyPuck row that is older than its normal delay was first read after `as_of`. A backfill gives this case.

The normal delay is `LIVE_FEED_MAX_AGE` for games and goalie lines, and `MONEYPUCK_MAX_AGE` for MoneyPuck rows.

A postponed game is left out and named in every mode.
A day with no stored game fails, because an empty forecast would read as a verified one.
The export reads the store in one transaction.

A `strict` export uses the running code, not the code of `as_of`.
The record names the code revision.

## Dependent artifacts

`hockey-model artifacts` compares each labelled fit with the store.

| Status | Meaning | `needs_rebuild` |
| --- | --- | --- |
| `current` | The training inputs have the same hashes. | false |
| `stale` | A training input changed, such as a corrected score or a later MoneyPuck row of a trained game. | true |
| `incompatible` | The saved basis differs from the code. | true |
| `legacy` | The fit has no provenance, so the check cannot tell. | false |
| `invalid` | The saved row does not parse, or it does not match its `artifact_id`. | true |

A final game after the training cutoff is not an input of the fit.
The command reports the count of such games in `newer_games`.
With `--forecast-dir`, the command also names each forecast whose fit is not the live fit.
That forecast stays valid evidence of what was issued.

## The MoneyPuck limitation

The backtest uses the MoneyPuck files of today for past games, and today's expected-goals model possibly trained on later games.
A source hash records which bytes a fit or a forecast used.
It does not remove this limitation.
The backtest report, the daily report, each forecast export, and the `artifacts` output carry the note.
The columns of the backtest game file are a separate contract (#290), and this change leaves them alone.

## Options not taken

- A predictions table in the store. It needs a schema bump, and a row in a mutable store is weaker evidence than a file.
- A replay from the live store with a time filter only. A rebuild or an upgrade can change old rows, so the replay would depend on the store.
- A copy of the whole SQLite store for each forecast. It is hundreds of megabytes.

## Not done here

The daily release does not yet publish the forecast export and its snapshot.
Until it does, no forecast is archived before the puck drop unless a person runs `forecast`.
A daily report is not a forecast file: nobody can replay it, so a consumer MUST NOT treat it as one.
The daily report carries the provenance fields.
A snapshot holds the final games of every season that the store keeps, so a file is some megabytes.
