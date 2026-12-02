# Play-by-play and shift backfill: the wide sample

Delivery step 4 of #35.
This report gives the per-season count of game status, the measured time-on-ice differences, and the tolerance that each one fixes, over the whole real backfill.
The design is `docs/design/pbp-shift-dataset.md`.
The earlier report, `docs/research/2026-11-29-pbp-shift-backfill.md`, measured 57 games of one season and named what this wider run must show.

## What was measured

The backfill read every final game of the seasons 2014-15 to 2026-27 from `2014-10-01` on: the play-by-play and the shift chart of the NHL feed, the boxscore, and the summary of a seeded sample of 150 games per past season from ESPN.
It ran on the store `~/.cache/hockey-model/real.db` on 2026-12-01 and 2026-12-02.
The store holds 16,268 final games.

Two commands made the measurement, and both write nothing that this report reads:

1. `hockey-model store reconcile` built the stints and stored the status of each of the 16,268 games.
2. `hockey-model store coverage` counted the final games of each season by status, and measured again from the stored rows each difference that a tolerance covers.

The coverage counts a row at a strength when the summary or the stints show time there.
The reconciled-count tables below hold only the games that a backfill read, so a game whose chart is missing is a row of "no status" and not a row of "incomplete".

## Check 3: the merged shift time against the boxscore

Each skater's merged shift time is compared with the time on ice of the newest boxscore revision.
The tolerance `TOI_TOLERANCE_S` is 5 seconds.

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 47481 | 0 | 0 | 0 | 946 | 104 |
| 2015-16 | 47556 | 0 | 0 | 0 | 900 | 65 |
| 2016-17 | 47409 | 0 | 0 | 0 | 112 | 39 |
| 2017-18 | 48780 | 0 | 0 | 0 | 109 | 17 |
| 2018-19 | 48888 | 0 | 0 | 0 | 103 | 53 |
| 2019-20 | 43632 | 0 | 0 | 0 | 118 | 110 |
| 2020-21 | 34252 | 0 | 0 | 0 | 173 | 192 |
| 2021-22 | 50379 | 0 | 0 | 2 | 901 | 404 |
| 2022-23 | 50381 | 0 | 0 | 0 | 191 | 44 |
| 2023-24 | 50389 | 0 | 0 | 0 | 212 | 110 |
| 2024-25 | 48273 | 0 | 0 | 0 | 241 | 53 |
| 2025-26 | 50147 | 0 | 0 | 0 | 211 | 81 |
| 2026-27 | 11916 | 0 | 0 | 145 | 679 | 173 |
| All | 579483 | 0 | 0 | 0 | 946 | 1445 |

The 99th percentile over all 579,483 lines is 0 seconds, so the rule that set the constant keeps it at 5.
The tail does not follow the percentile: 1,445 lines differ by more than 5 seconds, and 473 `incomplete` games fail the check because of them.
The widest difference is a 946-second line of the 2014-15 season.
The constant is not increased for the tail, because a percentile is not a bound on the tail, and the 99 percent that the design names are exact.

## Check 4: the time by strength and the shift count against ESPN

Each ESPN skater is joined to the roster of the game, then its even-strength, power-play, and short-handed time and its shift count are compared with the stints.
The sample held 1,863 games with an ESPN summary, and 94 skater rows did not join a player of the roster.

### Even strength

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 5328 | 0 | 5 | 76 | 589 | 61 |
| 2015-16 | 5351 | 0 | 3 | 72 | 906 | 54 |
| 2016-17 | 5354 | 0 | 8 | 78 | 894 | 60 |
| 2017-18 | 5364 | 0 | 1 | 38 | 1056 | 12 |
| 2018-19 | 5386 | 0 | 0 | 36 | 846 | 39 |
| 2019-20 | 5383 | 0 | 41 | 343 | 649 | 188 |
| 2020-21 | 5379 | 0 | 32 | 147 | 405 | 98 |
| 2021-22 | 5378 | 0 | 12 | 40 | 113 | 7 |
| 2022-23 | 5389 | 0 | 0 | 14 | 45 | 0 |
| 2023-24 | 5385 | 0 | 1 | 10 | 50 | 0 |
| 2024-25 | 4714 | 0 | 0 | 29 | 88 | 5 |
| 2025-26 | 5382 | 0 | 0 | 4 | 63 | 0 |
| 2026-27 | 2978 | 0 | 51 | 348 | 597 | 141 |
| All | 66771 | 0 | 7 | 70 | 1056 | 665 |

### Power play

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 3546 | 0 | 2 | 61 | 589 | 30 |
| 2015-16 | 3612 | 0 | 0 | 62 | 190 | 34 |
| 2016-17 | 3603 | 0 | 3 | 63 | 195 | 26 |
| 2017-18 | 3530 | 0 | 0 | 32 | 89 | 7 |
| 2018-19 | 3566 | 0 | 0 | 36 | 473 | 19 |
| 2019-20 | 3639 | 0 | 39 | 327 | 649 | 121 |
| 2020-21 | 3661 | 0 | 31 | 116 | 405 | 55 |
| 2021-22 | 3571 | 0 | 10 | 42 | 100 | 2 |
| 2022-23 | 3550 | 0 | 0 | 10 | 45 | 0 |
| 2023-24 | 3562 | 0 | 0 | 10 | 50 | 0 |
| 2024-25 | 2958 | 0 | 0 | 32 | 88 | 5 |
| 2025-26 | 3437 | 0 | 0 | 4 | 63 | 0 |
| 2026-27 | 1845 | 0 | 0 | 89 | 216 | 24 |
| All | 44080 | 0 | 5 | 56 | 649 | 323 |

### Short handed

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 3401 | 0 | 1 | 54 | 496 | 25 |
| 2015-16 | 3429 | 0 | 0 | 50 | 259 | 18 |
| 2016-17 | 3347 | 0 | 3 | 64 | 173 | 24 |
| 2017-18 | 3361 | 0 | 0 | 35 | 239 | 7 |
| 2018-19 | 3358 | 0 | 0 | 36 | 363 | 19 |
| 2019-20 | 3395 | 0 | 38 | 335 | 689 | 118 |
| 2020-21 | 3342 | 0 | 30 | 108 | 387 | 49 |
| 2021-22 | 3331 | 0 | 9 | 32 | 58 | 0 |
| 2022-23 | 3419 | 0 | 0 | 10 | 45 | 0 |
| 2023-24 | 3376 | 0 | 0 | 7 | 50 | 0 |
| 2024-25 | 2815 | 0 | 0 | 23 | 77 | 2 |
| 2025-26 | 3281 | 0 | 0 | 4 | 63 | 0 |
| 2026-27 | 1744 | 0 | 0 | 79 | 145 | 21 |
| All | 41599 | 0 | 4 | 53 | 689 | 283 |

`STRENGTH_TOI_TOLERANCE_S` is 70 seconds.
The earlier run of 57 games measured a 99th percentile of 2 seconds and set the constant to 5.
The wide sample gives a 99th percentile of 70 seconds at even strength, 56 at power play, and 53 at short handed.
One constant covers the three strengths, so the constant is 70, the value of the even-strength percentile rounded up to the 5-second grid of the design.

The percentile comes from the older seasons and from the 2026-27 games that are not settled yet:

1. At even strength, the 99th percentile of the seasons 2014-15 to 2018-19 is 36 to 78 seconds, and that of 2019-20 is 343.
2. At even strength, the 99th percentile of the seasons 2022-23 to 2025-26 is 4 to 29 seconds.
3. The largest difference of every season is between 45 and 1,056 seconds.

A constant of 70 seconds covers the ESPN disagreement that the source itself shows in the older seasons.
At 5 seconds, check 4 would fail on 214 more of the 1,894 games that have an ESPN summary.
The alternative is to keep 5 and to call the older seasons `incomplete`, which states a tighter check than the two sources support.
The report takes the measured value, because the design sets the two tolerances by the measured percentile.

The 2026-27 rows come from games that the backfill read in play or a day after, so the summary and the chart of those games are not stable yet.
That season holds 128 `provisional` games for the same reason.

### The shift count

The count of the merged stints is within 1 of the ESPN shift count on 66,523 of the 66,771 rows, and equals it on 64,942.
The rows that differ by more than the count tolerance of 1 are 248: 109 in the settled seasons and 139 in 2026-27.

| Season | Rows over the count tolerance |
| --- | --- |
| 2014-15 | 23 |
| 2015-16 | 9 |
| 2016-17 | 18 |
| 2017-18 | 14 |
| 2018-19 | 16 |
| 2019-20 | 8 |
| 2020-21 | 18 |
| 2021-22 | 1 |
| 2022-23 | 0 |
| 2023-24 | 0 |
| 2024-25 | 2 |
| 2025-26 | 0 |
| 2026-27 | 139 |

`SHIFT_COUNT_TOLERANCE` stays 1.
The earlier run found that no measured merge rule removes the difference of one, and the wide sample holds the same result: the settled seasons differ by 2 to 5 shifts on 109 rows out of 63,793, and 2026-27 differs by up to 14 on games that are not stable yet.
The value 1 is the best of the measured rules, so the report keeps it, and the rows beyond it stay `incomplete` and named in the check.
A constant of 5 would cover every row of a settled season, and it would also accept a difference of 5 shifts on a skater, which no measured rule explains.

## Per-season status

| Season | Reconciled | Provisional | Incomplete | No status |
| --- | --- | --- | --- | --- |
| 2014-15 | 1133 | 0 | 186 | 0 |
| 2015-16 | 1126 | 0 | 195 | 0 |
| 2016-17 | 1156 | 0 | 161 | 0 |
| 2017-18 | 1160 | 0 | 195 | 0 |
| 2018-19 | 1167 | 0 | 191 | 0 |
| 2019-20 | 835 | 0 | 377 | 0 |
| 2020-21 | 475 | 0 | 477 | 0 |
| 2021-22 | 902 | 0 | 498 | 1 |
| 2022-23 | 1127 | 0 | 273 | 0 |
| 2023-24 | 1093 | 0 | 307 | 0 |
| 2024-25 | 1040 | 0 | 301 | 57 |
| 2025-26 | 1097 | 0 | 296 | 1 |
| 2026-27 | 158 | 128 | 45 | 110 |
| All | 12469 | 128 | 3502 | 169 |

12,469 games of 16,268 are `reconciled`, which is 76.6 percent.
The 128 `provisional` games are the newest games, whose last revisit has not happened.
The 169 games with no status are the games that have no stints to reconcile: 167 shift charts came back empty, and 2 shift charts name a team of another game.

## Per-check counts

Each cell is the count of games that passed over the count of games that failed the check.
The table holds every stored status, so a failed check of a `provisional` game is in it too: 20 games fail `situation`, 9 fail `strength_toi`, and 5 fail `shift_toi` while they are provisional.
The table "Why a game is not reconciled" below counts only the 3,502 `incomplete` games, so it is smaller by those 34 checks.

| Check | 2014-15 | 2015-16 | 2016-17 | 2017-18 | 2018-19 | 2019-20 | 2020-21 | 2021-22 | 2022-23 | 2023-24 | 2024-25 | 2025-26 | 2026-27 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| espn_teams | 1318/1 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1400/0 | 1400/0 | 1400/0 | 1341/0 | 1393/0 | 331/0 |
| game_state | 1319/0 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1400/0 | 1400/0 | 1400/0 | 1341/0 | 1393/0 | 331/0 |
| goals_by_player | 1319/0 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1400/0 | 1400/0 | 1400/0 | 1341/0 | 1393/0 | 331/0 |
| goals_by_team | 1319/0 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1400/0 | 1400/0 | 1400/0 | 1341/0 | 1393/0 | 331/0 |
| roster | 1319/0 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1400/0 | 1400/0 | 1400/0 | 1340/1 | 1393/0 | 331/0 |
| shift_lengths | 1319/0 | 1321/0 | 1317/0 | 1355/0 | 1358/0 | 1212/0 | 952/0 | 1398/2 | 1400/0 | 1400/0 | 1341/0 | 1393/0 | 331/0 |
| shift_toi | 1293/26 | 1302/19 | 1307/10 | 1350/5 | 1345/13 | 1177/35 | 894/58 | 1251/149 | 1373/27 | 1339/61 | 1310/31 | 1359/34 | 321/10 |
| situation | 1157/162 | 1162/159 | 1185/132 | 1179/176 | 1185/173 | 839/373 | 499/453 | 964/436 | 1143/257 | 1138/262 | 1066/275 | 1125/268 | 269/62 |
| strength_toi | 1289/30 | 1280/41 | 1284/33 | 1334/21 | 1340/18 | 1197/15 | 938/14 | 1398/2 | 1400/0 | 1400/0 | 1337/4 | 1384/9 | 322/9 |

## Why a game is not reconciled

3,502 games are `incomplete`, and a game fails one or more checks.
This table counts a game once for each check that it failed.

| Check | Games |
| --- | --- |
| `situation` | 3168 |
| `shift_toi` | 473 |
| `strength_toi` | 187 |
| `shift_lengths` | 2 |
| `espn_teams` | 1 |
| `roster` | 1 |

The `situation` check fails a game when a stint holds fewer skaters than the situation code of an event allows.
It is the main cause, and it is widest in the seasons 2019-20 and 2020-21, where the shift chart of a game and its play-by-play disagree the most.

The 187 games that fail `strength_toi` do not share one cause. A game counts once for each cause that it has:

| Cause | Games |
| --- | --- |
| The shift count differs by more than 1 | 71 |
| A strength time differs by more than 70 seconds | 69 |
| No single skater of the team has the name | 42 |
| The skater has no shift | 21 |
| The newest ESPN summary was refused | 1 |

The cause `no single skater of the team has the name` is #386, and the refused summary is a game of the 2014-15 season whose ESPN summary lists no player statistic at all.

## Games that the feed did not give

169 games have no stints to reconcile, so `store reconcile` skips them and names the reason for each one:

1. 167 shift charts came back as `{"data":[],"total":0}`. The store keeps the read as a `shape_error` that says "lists no shift", and a later refresh reads the game again.
2. 2 games hold a shift chart of two other teams, and the game stays `failed`: game 2021020513 (NYI against WSH) holds a chart of STL and MIN, and game 2025020565 (NJD against BUF) holds a chart of VGK and SJS. Every foreign row names the requested game, so the parser cannot see it, and the stint builder refuses the whole game instead of dropping a row.

The second item is a fault of the feed, and it needs its own issue.
The empty shift charts are a data gap of the source, and the coverage report counts them in the "no status" column.

One game of the 2014-15 season is not skipped, and its ESPN summary has no player statement.
Its ESPN rows cannot join, so it fails `strength_toi`, and the check names the refused summary.

## What this run changed

1. `STRENGTH_TOI_TOLERANCE_S` goes from 5 to 70 seconds, which is the measured 99th percentile at even strength, rounded up to the 5-second grid.
2. A boxscore that the feed has not finalised is no longer a gap. The feed adds the goalie `starter` field only when the game reaches `OFF`, so a game at `FINAL` gives a `SourcePendingError` that is a note and not a failed read, and it no longer holds back `backfill_complete` or the sample of the ESPN games.
3. `--retry-failed` reads a boxscore, an event feed, or an ESPN page again that failed less than a day ago, so a parser fix takes effect at once.

## What remains

1. The `situation` check fails 3,168 games, and the seasons 2019-20 and 2020-21 hold most of them. The rule of the design is to keep the game `incomplete` and never to invent a skater, so this report does not change it.
2. #386 names the skaters who do not join, and 42 games fail because of them.
3. #387 asks for this wide measurement, and this report gives it. #387 and #35 close when the pull request lands.
