# Play-by-play and shift backfill: the measured tolerances

Delivery step 4 of #35.
This report records the constant for each reconciliation check, the per-season count of game status, and the evidence behind each number.
The design is `docs/design/pbp-shift-dataset.md`.

## What was measured

The measurement ran on a copy of the store, `.tmp/step4/store.db`.
The worker that ran it cannot write to the shared store.

The sample is every game of that store that carries both a newest play-by-play observation and a newest shift chart observation.
That is 57 games of the 2026-27 season, with 2,052 boxscore skater lines and 2,046 skater rows that join an ESPN skater.
All 57 games are regular season games of November 2026.

The sample is narrower than the design asks for.
The design names the first 500 backfilled games, which need a read of about 16,000 older games.
At the time of this measurement the backfill of the copy store read 3,971 of 16,149 play-by-play feeds, and its shift pass had not started.
A shift chart read of one game takes about 1.6 seconds, so the full sample needs about 7 more hours of reads.
The two constants below come from the 57 games.
They are provisional: the design freezes a constant on the 500-game sample, and this sample is not that one.
A later run that reads the wider sample must compare its 99th percentile with these values and state the result.

## Check 3: the merged shift time against the boxscore

Each skater's merged shift time is compared with the time on ice of the newest boxscore revision.

| Measure | Seconds |
| --- | --- |
| Games | 57 |
| Skater lines | 2,052 |
| Median difference | 0 |
| 95th percentile | 0 |
| 99th percentile | 0 |
| Largest difference | 4 |
| Lines with a difference | 10 |
| Lines over the constant | 0 |

`TOI_TOLERANCE_S` is 5.
The measurement keeps the constant on the 5-second grid that the design names, and 5 is the smallest value of that grid.
The 99th percentile is 0, and a percentile is not a bound on the tail.
The largest difference is 4 seconds, so 5 covers every measured line and no line fails.
A constant of 0 would fail the 10 lines that have any difference, and it would give no room for a clock boundary.

The check reads the newest boxscore revision, not `skater_games.toi_seconds` that the design names.
A comparison of the two tables over 584,627 rows found no difference, so the two choices give the same number.
The revision carries its own completeness, which the check needs to refuse an incomplete line.

## Check 4: the time by strength and the shift count against ESPN

Each ESPN skater is joined to the roster of the game, then its even-strength, power-play, and short-handed time and its shift count are compared with the stints.

| Strength | Skater rows | Median | 95th percentile | 99th percentile | Largest |
| --- | --- | --- | --- | --- | --- |
| Even strength | 2,046 | 0 | 0 | 2 | 4 |
| Power play | 1,255 | 0 | 0 | 2 | 4 |
| Short handed | 1,203 | 0 | 0 | 2 | 4 |

`STRENGTH_TOI_TOLERANCE_S` is 5.
The 99th percentile of all three strengths is 2 seconds, and 5 is that value rounded up to 5 seconds.

The table counts a row at a strength only when ESPN shows a nonzero time there.
The check also compares a row where ESPN shows zero, because that row still has a count of stints to explain.
There are 9 such power-play rows and 6 such short-handed rows, and every one of them is within the constant: the largest difference is 4 seconds and 2 seconds.
An even-strength row always has a time in the summary, so the table holds all 2,046 of them.

### The shift count

The count is exact on 2,036 of the 2,046 joined skater rows.
Each of the other 10 rows is one above the ESPN count.
The 10 rows show three causes, and they do not agree on one rule:

| Cause | Rows |
| --- | --- |
| A window that ends at a period end, and another that starts at the next period start | 2 |
| A window that a merge across a gap of 1 second joins | 3 |
| Both of these | 4 |
| A 2-second window that no other window joins | 1 |

Six of the 10 rows have a shift that the feed writes as one part before a period end and another after it.
Three of those six have no other cause, and the other four also have a 1-second gap that the plain count leaves unmerged.
Two rows have a 1-second gap and no period break, and one row is a 2-second window that no other window touches.

ESPN does not count a period split as one shift on most rows.
If it did, the merge across a period break would remove the difference, and that rule breaks 390 of the 2,046 rows instead.
So the two-part shift is not the cause of the count gap, and this measurement does not explain the gap.
The value of 1 is empirical: it covers every measured row, and the data gives no rule that removes the difference.

The plain merged count is the best of the rules that were measured:

| Rule | Rows that agree | Rows it fixes | Rows it breaks |
| --- | --- | --- | --- |
| Plain merged count | 2,036 of 2,046 | 0 | 0 |
| Merge two windows that join at a period break | 1,652 of 2,046 | 6 | 390 |
| Minimum shift length of 3 seconds | 1,951 of 2,046 | 7 | 92 |
| Merge across a gap of 1 second inside a period | 2,039 of 2,046 | 7 | 4 |
| Merge across a gap of 2 seconds inside a period | 2,023 of 2,046 | 6 | 19 |

The gap rule of 1 second agrees on more rows, and it fixes 7 of the 10.
It also breaks 4 rows that the plain count gets right, so it trades one error for another and does not remove the count difference.

The design says that the merged shift count equals `SHFT`, and the shift chart does not support an exact count on every row.
`SHIFT_COUNT_TOLERANCE` is therefore 1, and a row that differs by more than one fails the check.
All 10 measured rows are within that value.
The value is provisional, because the design freezes it on the 500-game sample.

## Per-season status

`store reconcile` over the copy store writes a status for 57 games, and all 57 are `provisional`.
Every one of the 57 games was read on 2026-11-29, which is inside the revisit window of the newest game, so no game is settled yet.

| Season | Reconciled | Provisional | Incomplete |
| --- | --- | --- | --- |
| 2026-27 | 0 | 57 | 0 |

The per-check counts over the 57 games:

| Check | Passed | Failed |
| --- | --- | --- |
| `goals_by_team` | 57 | 0 |
| `goals_by_player` | 57 | 0 |
| `shift_toi` | 57 | 0 |
| `strength_toi` | 54 | 3 |
| `situation` | 56 | 1 |
| `roster` | 57 | 0 |
| `shift_lengths` | 57 | 0 |
| `game_state` | 57 | 0 |
| `espn_teams` | 57 | 0 |

The four failed checks have two causes, and neither cause is a fault in a check:

1. Three games fail `strength_toi` with `no single skater of the team has the name`.
   Detroit dressed two skaters who the boxscore names `A. Johansson`, and the play-by-play holds their full first names, Albert and Anton.
   The join has only the boxscore name, so neither skater joins.
   The defect is tracked in #386.
2. One game fails `situation` at two events.
   At event 572, the game-end event of overtime, the code `0550` says 5-on-5 and the shift chart shows 4-on-4.
   At event 1147, a stoppage, the code `0531` says 5-on-3 and the shift chart shows 4-on-3 with only the home goalie on the ice.
   A game-end event has 2,163 of 4,548 rows with a zero goalie digit, so its code describes the strength at the last whistle and not the players at the last second.
   Check 5 keeps the rule of the design, and the game stays `provisional`.

## What the wide sample must show

A later run reads the shift charts of the older games and repeats this measurement.
It must state, for the wider sample, the same three tables above.
If the 99th percentile of a difference is more than the constant, the constant changes in that run, with the measured value in its pull request.

## The wide sample

`docs/research/2026-12-01-pbp-shift-coverage.md` gives that run, over the 16,268 final games of the seasons 2014-15 to 2026-27.
The 99th percentile of check 3 stays 0 seconds, so `TOI_TOLERANCE_S` stays 5.
The 99th percentile of check 4 is 70 seconds at even strength, 56 at power play, and 53 at short handed, so `STRENGTH_TOI_TOLERANCE_S` changes from 5 to 70.
The shift count keeps a tolerance of 1: 66,523 of the 66,771 rows are within 1, and the 248 rows beyond it name a cause that no measured merge rule explains.
The wide run also finds no surprise in check 5: 3,168 games fail `situation` and stay `incomplete`.
