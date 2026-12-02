# Play-by-play and shift backfill: the wide sample

Delivery step 4 of #35.
This report gives the per-season count of game status, the measured time-on-ice differences, and the tolerance that each one fixes, over the whole real backfill.
The design is `docs/design/pbp-shift-dataset.md`.
The earlier report, `docs/research/2026-11-29-pbp-shift-backfill.md`, measured 57 games of one season and named what this wider run must show.

## What was measured

The backfill read every final game of the seasons 2014-15 to 2026-27 from `2014-10-01` on: the play-by-play and the shift chart of the NHL feed, the boxscore, and the summary of a seeded sample of 150 games per past season from ESPN.
It ran on the store `~/.cache/hockey-model/real.db` on 2026-12-01 and 2026-12-02.
The store holds 16,268 final games.

Two commands made the measurement:

1. `hockey-model store reconcile` built the stints and stored the status of each of the 16,268 games.
2. `hockey-model store coverage` counted the final games of each season by status, and measured again from the stored rows each difference that a tolerance covers.

A game is settled when its play-by-play, its shift chart, its newest boxscore revision, and its newest ESPN summary were all read at or after the start of the game plus the last day of `REVISIT_AFTER_DAYS`.
A step `revisit_espn` reads the summary of a final game again at those days, because the host changes its time on ice after the last whistle.
A settled game is `reconciled` when every check passed, and `incomplete` otherwise.
The coverage measures a spread on the settled games only, and the report names their count: 15,971 of the 16,268 games.
A provisional game compares against an input that the source can still change, so its rows describe no final value.

The coverage counts a row at a strength when the summary or the stints show time there.
The status table below holds only the games that a backfill read, so a game whose chart is missing is a row of "unread" and not a row of "incomplete".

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
| 2026-27 | 7308 | 0 | 0 | 0 | 49 | 30 |
| All | 574875 | 0 | 0 | 0 | 946 | 1302 |

The 99th percentile over all 574,875 settled lines is 0 seconds, so the rule that set the constant keeps it at 5.
The tail does not follow the percentile: 1,302 lines differ by more than 5 seconds, and 473 `incomplete` games fail the check because of them.
The widest difference is a 946-second line of the 2014-15 season.
The constant is not increased for the tail, because a percentile is not a bound on the tail, and the 99 percent that the design names are exact.

## Check 4: the time by strength and the shift count against ESPN

Each ESPN skater is joined to the roster of the game, then its even-strength, power-play, and short-handed time and its shift count are compared with the stints.
1,895 games hold an ESPN summary read, which is 1,902 reads, and 8 of those reads are not ok.
Of the 1,895 games, 1,781 are settled, and 1,780 of them gave a joined skater row and a built stint, so the tables below measure 1,780 games.
84 joined skater rows did not join a player of the roster.

### Even strength

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 5328 | 0 | 5 | 76 | 589 | 255 |
| 2015-16 | 5351 | 0 | 3 | 72 | 906 | 203 |
| 2016-17 | 5354 | 0 | 8 | 78 | 894 | 284 |
| 2017-18 | 5364 | 0 | 1 | 38 | 1056 | 168 |
| 2018-19 | 5386 | 0 | 0 | 36 | 846 | 124 |
| 2019-20 | 5383 | 0 | 41 | 343 | 649 | 825 |
| 2020-21 | 5379 | 0 | 32 | 147 | 405 | 858 |
| 2021-22 | 5378 | 0 | 12 | 40 | 113 | 456 |
| 2022-23 | 5389 | 0 | 0 | 14 | 45 | 102 |
| 2023-24 | 5385 | 0 | 1 | 10 | 50 | 95 |
| 2024-25 | 4714 | 0 | 0 | 29 | 88 | 151 |
| 2025-26 | 5382 | 0 | 0 | 4 | 63 | 53 |
| All | 63793 | 0 | 7 | 61 | 1056 | 3574 |

### Power play

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 3546 | 0 | 2 | 61 | 589 | 135 |
| 2015-16 | 3612 | 0 | 0 | 62 | 190 | 119 |
| 2016-17 | 3603 | 0 | 3 | 63 | 195 | 139 |
| 2017-18 | 3530 | 0 | 0 | 32 | 89 | 102 |
| 2018-19 | 3566 | 0 | 0 | 36 | 473 | 74 |
| 2019-20 | 3639 | 0 | 39 | 327 | 649 | 534 |
| 2020-21 | 3661 | 0 | 31 | 116 | 405 | 530 |
| 2021-22 | 3571 | 0 | 10 | 42 | 100 | 259 |
| 2022-23 | 3550 | 0 | 0 | 10 | 45 | 57 |
| 2023-24 | 3562 | 0 | 0 | 10 | 50 | 59 |
| 2024-25 | 2958 | 0 | 0 | 32 | 88 | 92 |
| 2025-26 | 3437 | 0 | 0 | 4 | 63 | 29 |
| All | 42235 | 0 | 6 | 55 | 649 | 2129 |

### Short handed

| Season | Lines | Median | 95th percentile | 99th percentile | Largest | Over |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 3401 | 0 | 1 | 54 | 496 | 123 |
| 2015-16 | 3429 | 0 | 0 | 50 | 259 | 112 |
| 2016-17 | 3347 | 0 | 3 | 64 | 173 | 132 |
| 2017-18 | 3361 | 0 | 0 | 35 | 239 | 90 |
| 2018-19 | 3358 | 0 | 0 | 36 | 363 | 66 |
| 2019-20 | 3395 | 0 | 38 | 335 | 689 | 454 |
| 2020-21 | 3342 | 0 | 30 | 108 | 387 | 457 |
| 2021-22 | 3331 | 0 | 9 | 32 | 58 | 214 |
| 2022-23 | 3419 | 0 | 0 | 10 | 45 | 49 |
| 2023-24 | 3376 | 0 | 0 | 7 | 50 | 43 |
| 2024-25 | 2815 | 0 | 0 | 23 | 77 | 73 |
| 2025-26 | 3281 | 0 | 0 | 4 | 63 | 28 |
| All | 39855 | 0 | 4 | 51 | 689 | 1841 |

`STRENGTH_TOI_TOLERANCE_S` is 5 seconds, measured on the settled rows.
The settled rows of the newest complete season, 2025-26, give a 99th percentile of 4 seconds at each of the three strengths, which is 5 on the 5-second grid of the design.
A pooled 99th percentile over every settled season is 61 seconds at even strength, 55 at power play, and 51 at short handed, and it describes no season, because the older seasons alone give that value:

| Season | Even strength p99 | Power play p99 | Short handed p99 |
| --- | --- | --- | --- |
| 2014-15 | 76 | 61 | 54 |
| 2015-16 | 72 | 62 | 50 |
| 2016-17 | 78 | 63 | 64 |
| 2017-18 | 38 | 32 | 35 |
| 2018-19 | 36 | 36 | 36 |
| 2019-20 | 343 | 327 | 335 |
| 2020-21 | 147 | 116 | 108 |
| 2021-22 | 40 | 42 | 32 |
| 2022-23 | 14 | 10 | 10 |
| 2023-24 | 10 | 10 | 7 |
| 2024-25 | 29 | 32 | 23 |
| 2025-26 | 4 | 4 | 4 |

The settled games of 2026-27 hold no ESPN summary, because no game of that season is due for its revisit, so that season gives no row to check 4.

At 5 seconds, 400 `incomplete` games fail `strength_toi`, and the seasons 2019-20 and 2020-21 hold 130 of them.
A game of an older season that the summary disagrees with stays `incomplete`, as a game beyond `SHIFT_COUNT_TOLERANCE` does, and its stints are still stored and named in the check.
The alternative is a per-era constant: the measured eras are 2014-19, 2019-21, and 2022-26, and each one needs a constant, a way to choose the era of a game, and a statement of which era a published dataset trusts.
#407 holds that alternative.

The revisit is not a guess.
The 83 provisional games of 2026-27 that hold a summary give a 99th percentile of 348 seconds at even strength against the summary of their game night, and 89 and 79 at the other two strengths.
A game that the store compares against a summary of the game night is not settled, so the summary joins the play-by-play, the shift chart, and the boxscore revision in the settled rule.

### The shift count

The count of the merged stints is within 1 of the ESPN shift count on 63,684 of the 63,793 settled rows, and equals it on 62,109.
The rows that differ by more than the count tolerance of 1 are 109.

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

`SHIFT_COUNT_TOLERANCE` stays 1.
The earlier run found that no measured merge rule removes the difference of one, and the wide sample holds the same result: the settled seasons differ by 2 to 5 shifts on 109 rows out of 63,793.
The value 1 is the best of the measured rules, so the report keeps it, and the rows beyond it stay `incomplete` and named in the check.
A constant of 5 would cover every row of a settled season, and it would also accept a difference of 5 shifts on a skater, which no measured rule explains.

## Per-season status

| Season | Reconciled | Provisional | Incomplete | Unread | Measured | ESPN games |
| --- | --- | --- | --- | --- | --- | --- |
| 2014-15 | 1127 | 0 | 192 | 0 | 1319 | 149 |
| 2015-16 | 1123 | 0 | 198 | 0 | 1321 | 150 |
| 2016-17 | 1146 | 0 | 171 | 0 | 1317 | 150 |
| 2017-18 | 1150 | 0 | 205 | 0 | 1355 | 150 |
| 2018-19 | 1161 | 0 | 197 | 0 | 1358 | 150 |
| 2019-20 | 804 | 0 | 408 | 0 | 1212 | 150 |
| 2020-21 | 457 | 0 | 495 | 0 | 952 | 150 |
| 2021-22 | 890 | 0 | 510 | 1 | 1400 | 150 |
| 2022-23 | 1121 | 0 | 279 | 0 | 1400 | 150 |
| 2023-24 | 1089 | 0 | 311 | 0 | 1400 | 150 |
| 2024-25 | 1035 | 0 | 306 | 57 | 1341 | 131 |
| 2025-26 | 1096 | 0 | 297 | 1 | 1393 | 150 |
| 2026-27 | 158 | 128 | 45 | 110 | 203 | 0 |
| All | 12357 | 128 | 3614 | 169 | 15971 | 1780 |

12,357 games of the 16,268 are `reconciled`, which is 76.0 percent.
The 128 `provisional` games are the newest games, whose last revisit has not happened.
The 169 games with no status are the games that have no stints to reconcile: 167 shift charts came back empty, and 2 shift charts name a team of another game.
The "Measured" column gives the settled games of each season, which is the count that a spread covers.
The "ESPN games" column gives the settled games of each season that hold a summary and a stint, which is the count that check 4 measures.

## Per-check counts

Each cell is the count of games that passed over the count of games that failed the check.
The table holds every stored status, so a failed check of a `provisional` game is in it too: 20 games fail `situation`, 10 fail `strength_toi`, and 5 fail `shift_toi` while they are provisional.
The table "Why a game is not reconciled" below counts only the 3,614 `incomplete` games, so it is smaller by those 35 checks.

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
| strength_toi | 1282/37 | 1277/44 | 1272/45 | 1321/34 | 1334/24 | 1150/62 | 884/68 | 1360/40 | 1390/10 | 1391/9 | 1328/13 | 1379/14 | 321/10 |

## The `situation` check in the modern seasons

The check fails 3,168 `incomplete` games, and most of those failures are not a gap in the shift chart.
The settled games of the seasons 2022-23 to 2025-26 give 1,461 failing events in 1,062 games, and each one sits at a known distance from a stint change:

| Season | Games that fail | Failing events | At a stint boundary | Away from a boundary |
| --- | --- | --- | --- | --- |
| 2022-23 | 257 of 1,400 | 410 | 360 | 50 |
| 2023-24 | 262 of 1,400 | 338 | 335 | 3 |
| 2024-25 | 275 of 1,341 | 361 | 356 | 5 |
| 2025-26 | 268 of 1,393 | 352 | 352 | 0 |
| All | 1,062 | 1,461 | 1,403 | 58 |

The three boundary event types, `game-end`, `period-end`, and `period-start`, give 1,103 of those events, which is 75.5 percent, and every one of them is at a stint boundary.
#403 names the cause: the situation code of a game-end or period-end event describes the state after play, and that code counts the goalie as a skater.
Another 300 events, 20.5 percent, are at a boundary and are not one of those types, and the last 58, 4.0 percent, are away from any boundary.
The last group is the shape of a real chart gap, and 50 of the 58 are in 2022-23.
The comment on #403 gives the count of each event type.

## Why a game is not reconciled

3,614 games are `incomplete`, and a game fails one or more checks.
This table counts a game once for each check that it failed.

| Check | Games |
| --- | --- |
| `situation` | 3168 |
| `shift_toi` | 473 |
| `strength_toi` | 400 |
| `shift_lengths` | 2 |
| `espn_teams` | 1 |
| `roster` | 1 |

The `situation` check fails a game when a stint holds fewer skaters than the situation code of an event allows.
It is the main cause, and it is widest in the seasons 2019-20 and 2020-21, where the shift chart of a game and its play-by-play disagree the most.

The 400 games that fail `strength_toi` do not share one cause. A game counts once for each cause that it has:

| Cause | Games |
| --- | --- |
| A strength time differs by more than 5 seconds | 299 |
| The shift count differs by more than 1 | 63 |
| No single skater of the team has the name | 42 |
| The skater has no shift | 20 |
| The newest ESPN summary was refused | 1 |

The cause `no single skater of the team has the name` is #386, and the refused summary is a game of the 2014-15 season whose ESPN summary lists no player statistic at all.
The strength time is the cause in 299 games, and that is the consequence of the constant: the settled rows of the older seasons disagree with the summary by more than 5 seconds on more rows than the newest season does.
#407 holds the decision on that.

## Games that the feed did not give

169 games have no stints to reconcile, so `store reconcile` skips them and names the reason for each one:

1. 167 shift charts came back as `{"data":[],"total":0}`. The store keeps the read as a `shape_error` that says "lists no shift", and a later refresh reads the game again.
2. 2 games hold a shift chart of two other teams, and the game stays `failed`: game 2021020513 (NYI against WSH) holds a chart of STL and MIN, and game 2025020565 (NJD against BUF) holds a chart of VGK and SJS. Every foreign row names the requested game, so the parser cannot see it, and the stint builder refuses the whole game instead of dropping a row.

The second item is a fault of the feed, and it needs its own issue.
The empty shift charts are a data gap of the source, and the coverage report counts them in the "unread" column.

One game of the 2014-15 season is not skipped, and its ESPN summary has no player statement.
Its ESPN rows cannot join, so it fails `strength_toi`, and the check names the refused summary.

## What this run changed

1. The newest ESPN summary joins the settled rule. A game that the store compares against a summary of the game night is not settled, and a new step `revisit_espn` reads the summary of each final game again at the revisit days.
2. `store coverage` measures the time differences on the settled games only, because a provisional game compares against an input that the source can still change.
3. `STRENGTH_TOI_TOLERANCE_S` is 5 seconds, measured on the settled rows of 2025-26. The older seasons that the summary disagrees with stay `incomplete`, and #407 holds the per-era alternative.
4. A boxscore that the feed has not finalised is no longer a gap. The feed adds the goalie `starter` field only when the game reaches `OFF`, so a game at `FINAL` gives a `SourcePendingError` that is a note and not a failed read, and it no longer holds back `backfill_complete` or the sample of the ESPN games.
5. `--retry-failed` reads a boxscore, an event feed, or an ESPN page again that failed less than a day ago, so a parser fix takes effect at once.

## What remains

1. The `situation` check fails 3,168 `incomplete` games. 75.5 percent of the modern failures are the boundary event types of #403, and the last 4.0 percent are a real chart gap that the check is right to name. The rule of the design is to keep the game `incomplete` and never to invent a skater, so this report does not change it.
2. #386 names the skaters who do not join.
3. #407 holds the per-era tolerance.
4. #387 asks for this wide measurement, and this report gives it. #387 and #35 close when the pull request lands.
