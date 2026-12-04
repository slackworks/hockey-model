# Publish play-by-play and shift data as release assets (#332)

**Superseded by [model-report.md](model-report.md) (#443).**
No `pbp-<season>` release was published.
The commands `pbp-export`, `pbp-index`, and `pbp-publish`, the script `scripts/publish-pbp.sh`, and the `publish-pbp` workflow are to be removed, as "What happens to the play-by-play publish" in that file says.
The text below describes the code until then, and "The redistribution question" holds the current decision.

## Problem

#35 builds a reconciled play-by-play and shift dataset inside the hockey-model store.
No supported way exists for a consumer to read it.
hockey-model publishes only the daily report releases (#111, #196, #257).
A betting consumer captured this data itself, and asked to read it from hockey-model instead.

## What is published

The daily report assets set the pattern, and this design reuses it:
a consumer reads a release asset, a schema sits beside the code, and the publish step validates before any upload.

One release per season holds the play-by-play and shift assets for that season.
The release is tagged `pbp-<season>`, such as `pbp-20252026`.
A published asset is never replaced.
A new reconciliation adds a new asset and leaves every earlier asset in place.

Each release carries three kinds of asset:

| Asset | Contents |
| --- | --- |
| `pbp-<season>-<game_id>-<pbp_obs>-<shift_obs>.json` | the events of one game, plus the roster of that game |
| `pbp-<season>-<game_id>-<pbp_obs>-<shift_obs>-shifts.json` | the stints of one game, by strength |
| `index-pbp-<season>.json` | every read of the release, its game date range, and its sha256 |

A file per game keeps one asset small, so a consumer that needs one game downloads one file.
A consumer that needs a date range reads the index, picks the games it wants, and downloads them.
The index names a **date range** and a **hash** for every asset, which the acceptance criteria of #332 name.
The index holds one row per game read.
A game with more than one read has one row for each, and each row names its own assets.

### The name carries the read

The two observation ids are the identity of one reconciliation, which #35 builds.
Both ids go in the file name, so the name says which read the file holds.

The two ids are the identity of one read only because the asset holds nothing else that the store makes again.
Three store operations change a row under one pair:

- A new boxscore revision changes the result of a settle check, so the same pair turns from `provisional` to `reconciled`.
- A re-reconcile writes a new `checked_at` with the same pair.
- `event_rebuild` rewrites the rows of an observation in place, because the observation keeps its `obs_id`.

The status and the `checked_at` time therefore live in the index entry and not in the asset.
The index is mutable already, and its entry carries the newest check of the pair.
The rows of the events asset and of the shifts asset change under one pair only through a rebuild.

A publish of a pair that the index already lists replaces its entry, because the newest check of the pair may have another status or time.
The assets do not go up again, because their names and their bytes are the same.
A publish of a pair that the index lists with the same values writes the index that the release holds and exits 0.

A rebuild of a game rewrites its rows and keeps the pair, so a published asset of that pair holds the rows of the earlier parse.
The design does not publish a rebuilt game under a new name.
A rebuild after a publish is the case that the design does not cover yet, and it needs a content hash or a rebuild generation in the name.
Until then a publish of a rebuilt game stops on "other bytes".
The message names both choices: leave the old asset as published, or delete it by hand and publish the game again.

A game that turns `incomplete` does not stay in `games`.
The store is the authority on a status, so a publish removes every entry of a listed game whose newest reconciliation is `incomplete`, and the game appears only under `withheld`.
Its assets stay on the release, because a published asset never changes.
A game that this run reads to a publishable status leaves `withheld`, because a list that names the same game twice misleads a consumer.
A game with no status row keeps its entry, because `event_rebuild` invalidates the status for a few hours, and an entry must not move out and back in that time.

The shift asset repeats the two ids of its own read in its body, so a consumer that downloads one file knows the name its match must have.

## The row contract

Every event row carries the identity that #82 records:

| Field | Source |
| --- | --- |
| `game_id` | `pbp_events.game_id` |
| `event_id` | `pbp_events.event_id` |
| `obs_id` | `pbp_events.obs_id` |
| `source_fetched_at` | `observations.fetched_at` of `obs_id` |
| `parser` | `pbp_events.parser` |

`source_fetched_at` is the observation time of the read that produced the row.
A consumer tells a correction from a new event by the pair `(event_id, obs_id)`.
A revised play keeps both versions, because the two reads have different `obs_id` values.

Observation identity is per file, not per row.
One asset holds the rows of one play-by-play observation, and the two ids in its name are that observation and the shift read it reconciles against.
A consumer that needs every version of a game lists the index entries of that game and downloads the assets each one names.

The shifts asset carries `pbp_obs` and `shift_obs` at the top level, so a consumer joins the stints of one asset to the events of the same reconciliation.
It also carries the strength of each stint, which `strength_of` from #35 computes.

## Validation

Three schema files sit beside the code, as `daily_report.schema.json` does:

- `src/hockey_model/pbp_events.schema.json` for a game's events and roster.
- `src/hockey_model/pbp_shifts.schema.json` for a game's stints.
- `src/hockey_model/pbp_index.schema.json` for the release index.

`additionalProperties` is false at every object level, so a new field changes the schema in the same commit.
`schema_version` starts at 1 and rises by one on a field removal, a rename, a type change, or a change of a field's meaning.
A new optional field does not raise it.
The rules are those of `docs/design/report-contract.md`.

`hockey-model pbp-publish` validates each asset against its schema before any upload, and it names the schema and the JSON path of an invalid asset.
The older `pbp-export` and `pbp-index` commands check the same two files, one game at a time.

## Where the check runs

1. `pbp-publish` exports every game of the run, one at a time. Each asset is checked against its schema in the same call. An invalid asset leaves no file, the game is named, and the run keeps the other games.
2. `pbp-publish` then writes the index one time, for every game that it exported. It checks each asset again, reads the index that is already on the release, adds the new entries, and replaces the entry of a listed pair whose newest check changed. It is the same read-modify-write that `report-index` does.
3. `scripts/publish-pbp.sh` uploads an asset only when the release does not already hold it. A file with the same name and other bytes stops the run, which `publish-release.sh` already does for the wheel.

One run names its games in one way: `--all-games` for every game of `--season`, `--games-file` for a list of game ids, or `--game` for one id.
The index is written once, at the end of the run, and it holds the entry of every game that the run published.
A game that the store cannot publish does not stop the run. The run names it in its log, publishes the other games, and exits non-zero.

The season comes from the store, which names it for every game.
`--season` is a check, and the command refuses a value that names another season.
`scripts/publish-pbp.sh` still takes `--season`, because it names the release tag and the index file before it opens the store.

### The concurrency window

The publish job runs one at a time per season, in a group such as `hockey-model-pbp-<season>`, because the index is a read-modify-write of one asset.

A data asset cannot be replaced.
The script uploads a new data asset with no `--clobber`, and the server refuses a name that the release holds with a 422 `already_exists`.
So two runs of one game cannot both succeed, and the server enforces the "never replace a published asset" rule.

The hazard is a lost update on the index.
The script reads the index, adds one game, and uploads it with `--clobber`.
Two publishes of different games that run at the same time both read index v1.
Each adds its own game, and the second upload drops the entry of the first.
Both runs report success, and the asset of the first game stays on the release with no index entry.

GitHub offers no compare-and-swap upload, so the rule holds only while one publish runs per season.
The concurrency group is the control, and it is a must.

### The publish workflow

`.github/workflows/publish-pbp.yml` holds the group (#391).
It runs on a manual dispatch that names a season and one game, or a short list of games.
The group is `hockey-model-pbp-<season>`, and `cancel-in-progress` is false.
It is on the workflow and not on a job, so no second job of a run starts beside the publish.

The run checks the season shape and reads the game list first, because those two checks need only the repository.
A typo in either one stops the run before the restore.
The run then restores the store that the newest prepare run saved on main, reconciles each named game, and publishes each one.
`scripts/pbp-games.sh` reads the input once, and the reconcile step and the publish step both read its list, so a run publishes the games that it reconciled.
The store is not saved again: the next prepare reconciles the game anyway.

The reconcile of a named game is the check that every game of the list is publishable.
`store reconcile --game` exits 1 for a game that it skips or that it reads to `incomplete`, so one unpublishable game stops the run before the first upload.
A run over every game reports its counts and exits 0, because a game with bad inputs is not a fault of the run that found it.

Every prepare job saves the store even when it fails or stops early, and the restore takes the newest save, so the newest save can come from a prepare that stopped before the backfill finished.
A store with no `.backfilled` marker is partial, so it holds old games that the backfill has not reached.
The status of a game whose reads are all before its revisit day is `provisional` before any check runs, as `_is_settled` decides (`src/hockey_model/store/reconcile_game.py`).
`provisional` is a published status, so a partial store publishes an old game without reading its check result.
A game imported from another capture has one read, and that read keeps the import time, so it is the common case.
The run therefore refuses a store that has no marker, and it names the cache entry that it read.

The marker means that a backfill finished once.
`scripts/daily-prepare.sh` writes it once, after a backfill reaches 2014-10-01, and every later prepare runs a plain refresh and leaves it in place.
It does not mean that the save came from a good prepare: the prepare after it runs a plain refresh, and its job saves even when that refresh fails.
A store whose later refresh failed still passes the gate, and it is still complete up to its last good refresh.
Read the marker as the end of one backfill, and not as the health of the store.

The release token comes from the `PBP_RELEASE_TOKEN` secret, and it is set on the publish step alone.
The reconcile step runs package code and carries no token.

GitHub keeps one waiting job for a group, and a newer waiting job replaces the older one.
A publish that waits behind another is therefore dropped, and it shows as cancelled in the list of runs.
Dispatch one run at a time for a season.
A dropped run's games are not published, and nothing says so beyond the cancelled run in the list.
Dispatch a dropped run's games again by hand.
The lost work is small, because a dispatch is manual and rare.

A whole season does not go through this workflow today.
`scripts/publish-pbp.sh` publishes one game per call, so a season publish is one call for each game, and each call re-reads and re-uploads the index.
One call that adds every named game to the index once is #393.
The asset cap of a full season is #388.

### The trust boundary

A publish takes `--db` and `--assets` from its operator.
The schema check reads the files in `--assets`, and the upload sends those same files.
The two steps are separate calls, so the check does not bind the bytes that the upload sends.

The job therefore trusts both paths:

- A `--db` that names a store the operator did not build publishes the rows of that store.
- An `--assets` directory that another process can write lets that process swap a file between the check and the upload.

The boundary is the publish job itself.
An attacker who reaches either path already controls the job, and wins nothing more.
The rule is that `--assets` is a private directory of the job, and no other process writes to it.

A publish that fails after it uploads an asset keeps that asset.
A retry uploads only what the release lacks.
A retry that finds its own read in the index uploads nothing and exits 0, because the index names every asset of the release and an asset goes up before the index that names it.
A retry after a failed index upload finds the release with its data assets and no index, and it stops: a new index would list only the games of that run.

## Ordering the assets are written in

A game is publishable when `event_status` says `reconciled` or `provisional`.
An `incomplete` game is not published, and the index counts it under `withheld` with the count of each failed check, so a consumer sees what the release leaves out.

`provisional` games are published because a consumer needs the data before the last revisit.
The index entry records the status and the `checked_at` time of the newest check of that pair, so a consumer reads the status of a game from the index.

## The asset cap of one release

GitHub holds at most 1,000 assets in one release, and each file must stay under 2 GiB.
One read is two assets, and the index is one more, so a release holds at most 499 reads of one season.

A regular season holds about 1,300 games and a season with playoffs about 1,400.
A full season at two assets per game would pass the cap, so one release is not enough for every game of a season.
A partial season stays inside the cap, so the first publish does.

`pbp-publish` refuses a write that would pass the cap, and it names the fix.
The check counts the assets that the release holds plus the assets that the run adds.
The count of the release already holds its index, so a run that replaces the index adds no asset for it.
The command names each file that it wrote, and `scripts/publish-pbp.sh` passes it the asset names of the release.
The command then counts a name only when the release lacks it, so a run that only replaces a listed entry adds nothing and fits at the cap.
A run of many games counts the whole run, so one check covers every asset that it adds.
The split is a follow-up and not a decision of this design.
A shard of a season, such as a month, is the first option.
A second release per season is the other, and it changes the tag, which a consumer reads from the index.
Both need a decision on the consumer side, and neither changes an asset that the release already holds.

## The redistribution question

**Decision of the owner, 2026-12-04.**

The repository stays public.
Ben accepts the risk under the [NHL Terms of Service](https://www.nhl.com/info/terms-of-service), updated 2025-10-29.
Sections 2 and 7 of those terms bar scraping, and bar distribution of NHL content or its entry into a database without written consent.
The NHL has not given consent.
The same acceptance covers published values that come from MoneyPuck data.
The README states that MoneyPuck allows non-commercial use only and asks for credit.

hockey-model publishes model outputs, and derived per-game summary stats that it computes as features for consumers or for its own models.
It does not publish event-level play-by-play, per-event rosters, or shift and stint tables.

If the NHL objects, make the repository private, or delete the published releases.

This decision does not allow the publish that this file describes.

## Acceptance criteria

| Criterion | Where it is met |
| --- | --- |
| A consumer lists and downloads assets for a date range without parsing file names | the index carries `game_date` for each asset |
| Each asset validates against its published schema | `pbp-publish` validates each asset before the upload |
| A revised play keeps both versions, with their observation times | `(event_id, obs_id)` on every row, `source_fetched_at`, and one asset per read |
| The README documents the assets with one example row | the "The published play-by-play dataset" section of `README.md` |

## Options not taken

- **One large asset per season.** A consumer that needs one game downloads the whole season, and one invalid row withholds every game.
- **A database dump as an asset.** A consumer then needs SQLite and the exact store schema, which the consumer-API design (#80) refuses.
- **Publishing to a branch or a Pages site.** These are mutable, so a published version would change under a consumer, and the issue requires immutable assets.
- **One fixed name per game.** The name then carries no read, so a rebuild either replaces a published asset or has no name to write.
