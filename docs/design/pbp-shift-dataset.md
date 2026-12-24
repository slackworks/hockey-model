# Play-by-play and shift dataset (#35)

## Goal

Store NHL play-by-play events, shift charts, and a sample of ESPN game summaries, with every revision.
Derive stints (spans with one set of players on the ice) and check them against independent totals.
This issue builds data only. No model reads it, and no prediction changes.

The owner decisions in the issue body are settled: the three endpoints are approved, the revisit days, the ESPN sample, and the reconciliation checks.
This design adds the exact tables and the stint method.

## Prerequisites

- [payload-archive.md](payload-archive.md) (#82): the `payloads` and `observations` tables and `store rebuild`. The issue body planned its own `raw_payloads` table; use the shared archive instead, so one scheme serves both issues.

## Sources

| Source name | URL | Host policy |
| --- | --- | --- |
| `nhl_pbp` | `https://api-web.nhle.com/v1/gamecenter/{game_id}/play-by-play` | existing `api-web.nhle.com` policy |
| `nhl_shifts` | `https://api.nhle.com/stats/rest/en/shiftcharts?cayenneExp=gameId={game_id}` | add `api.nhle.com` to `HOST_POLICIES` in `sources/policy.py` with `min_interval_s=0.5` |
| `espn_summary` | `https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/summary?event={espn_id}` | existing ESPN policy; sanitize with `strip_market_fields` before the hash |

Do not add these names to `KNOWN_SOURCES` in `store/source_reads.py` (issue body rule).

## Tables

A new schema version, through `hockey-model store upgrade`.
Every derived row names the observation it came from, so a rebuild can replace one derivation.

```sql
CREATE TABLE pbp_events (
    obs_id INTEGER NOT NULL REFERENCES observations (obs_id),
    game_id INTEGER NOT NULL,
    event_id INTEGER NOT NULL,
    sort_order INTEGER NOT NULL,
    period INTEGER NOT NULL,
    period_type TEXT NOT NULL CHECK (period_type IN ('REG', 'OT', 'SO')),
    period_second INTEGER NOT NULL,   -- seconds since the period start, from timeInPeriod
    game_second INTEGER,              -- NULL in a shootout
    type TEXT NOT NULL,               -- typeDescKey
    situation_code TEXT,              -- four digits: away goalie, away skaters, home skaters, home goalie
    owner_team TEXT,                  -- team code of eventOwnerTeamId
    x REAL, y REAL,                   -- raw feed coordinates; NULL when absent
    attack_x_sign INTEGER,            -- +1 or -1: the sign of x toward the net that owner_team attacks; NULL when unknown
    zone TEXT, shot_type TEXT,
    player1 INTEGER, player2 INTEGER, player3 INTEGER,   -- see the role map below
    goalie_in_net INTEGER,
    home_score INTEGER, away_score INTEGER,              -- after the event, when the feed gives it
    game_state TEXT NOT NULL,                            -- the feed gameState, such as OFF or LIVE
    PRIMARY KEY (obs_id, event_id)
);
CREATE TABLE shifts (
    obs_id INTEGER NOT NULL REFERENCES observations (obs_id),
    game_id INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    team TEXT NOT NULL,
    period INTEGER NOT NULL,
    start_second INTEGER NOT NULL,    -- game seconds
    end_second INTEGER NOT NULL,
    shift_number INTEGER,
    PRIMARY KEY (obs_id, player_id, period, start_second)
);
CREATE TABLE stints (
    game_id INTEGER NOT NULL,
    pbp_obs INTEGER NOT NULL, shift_obs INTEGER NOT NULL,
    stint INTEGER NOT NULL,           -- 1, 2, ... in time order
    period INTEGER NOT NULL,
    start_second INTEGER NOT NULL, end_second INTEGER NOT NULL,
    home_skaters TEXT NOT NULL, away_skaters TEXT NOT NULL,   -- JSON arrays of sorted ids
    home_goalie INTEGER, away_goalie INTEGER,                 -- NULL when the net is empty
    PRIMARY KEY (game_id, pbp_obs, shift_obs, stint)
);
CREATE TABLE espn_skater_toi (
    obs_id INTEGER NOT NULL, game_id INTEGER NOT NULL, nhl_id INTEGER,
    espn_id INTEGER NOT NULL, espn_name TEXT NOT NULL, toi INTEGER, pp_toi INTEGER, sh_toi INTEGER, es_toi INTEGER,
    shifts INTEGER,
    PRIMARY KEY (obs_id, espn_id)
);
CREATE TABLE event_status (
    game_id INTEGER NOT NULL, pbp_obs INTEGER NOT NULL, shift_obs INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('provisional', 'reconciled', 'incomplete')),
    checked_at TEXT NOT NULL,
    notes TEXT NOT NULL,              -- JSON list of failed check names and values
    PRIMARY KEY (game_id, pbp_obs, shift_obs)
);
```

Add views `latest_pbp_events`, `latest_shifts`, and `latest_stints` that pick the rows of the newest observation of each game.
The newest observation is the newest one of the game with the status `ok` or `shape_error`, by fetch time and then by observation id (view `latest_event_observations`).
A fetch that the parser refused is the newest one, so its game has no rows, and the view never serves an older fetch in its place.
A fetch that failed to answer (`http_error`, `store_error`) does not count.

Role map for `player1` to `player3` (verify on the fixtures, and change the map if a feed key differs):

| type | player1 | player2 | player3 |
| --- | --- | --- | --- |
| `goal` | `scoringPlayerId` | `assist1PlayerId` | `assist2PlayerId` |
| `shot-on-goal`, `missed-shot` | `shootingPlayerId` | | |
| `blocked-shot` | `shootingPlayerId` | `blockingPlayerId` | |
| `faceoff` | `winningPlayerId` | `losingPlayerId` | |
| `penalty` | `committedByPlayerId` | `drawnByPlayerId` | `servedByPlayerId` |
| `hit` | `hittingPlayerId` | `hitteePlayerId` | |
| `giveaway`, `takeaway` | `playerId` | | |

## Time and direction

- `game_second = (period - 1) * 1200 + period_second` for periods 1 to 3. A regular season OT period starts at 3600. A playoff OT period `p` starts at `3600 + (p - 4) * 1200`.
- A shootout event (`period_type = 'SO'`) gets `game_second` NULL and is in no stint.
- Direction: `homeTeamDefendingSide` is `left` or `right` for the event. The home team attacks the other side. `attack_x_sign` is `+1` when the owner team attacks the net at positive x. When the feed has no defending side, `attack_x_sign` is NULL. Never guess it from the period number.

## Stint method

For each game and period:

1. Shift clocks are `MM:SS` from the period start. Convert to game seconds. Compute the length from the start and the end, because `duration` can be null. A 2019-20 chart gives an empty end clock on a row whose duration is `00:00`, and that row is a shift of no length, so its end is its start.
2. Drop a shift with `end <= start` and add its row to the status notes.
3. Merge the shifts of one player that overlap or touch into one interval.
4. The boundaries are every merged start and end. Between two neighbor boundaries `a < b`, the players on the ice are the merged intervals with `start <= a` and `end >= b`.
5. Split the players by team and by position (`G` from `rosterSpots` of the play-by-play). A team with no goalie on the ice has an empty net.
6. Join neighbor spans that have the same players into one stint.
7. An event at game second `t` belongs to the stint with `start < t <= end`. A goal at a line change therefore belongs to the players on the ice before the change. An event at `t = 0` of a period belongs to the first stint of that period.

## Reconciliation

Each check writes its result into `event_status.notes`.

1. Goals by team in the play-by-play, without shootout goals, equal the stored final score minus the shootout winner increment.
2. Goals by player equal `skater_games.goals`.
3. Each skater's merged shift time is within `TOI_TOLERANCE_S` of `skater_games.toi_seconds`. Measure the differences on the settled games, set the constant at the 99th percentile, rounded up to 5 seconds, and freeze it in the pull request of delivery step 4.
4. In the ESPN sample, stint time by strength is within `STRENGTH_TOI_TOLERANCE_S` of `PPTOI`, `SHTOI`, and `ESTOI`, and the merged shift count is within `SHIFT_COUNT_TOLERANCE` of `SHFT`. The count tolerance of 1 is empirical and unexplained: 63,684 of the 63,793 settled rows are within it, and no rule that was measured removes the other 109. `docs/research/2026-12-01-pbp-shift-coverage.md` gives the measured rows and the rules. Set the two time tolerances in the same way, on the settled games only, because a provisional game compares against an input that the source can still change.
5. A stint with fewer skaters than `situation_code` gives, at an event inside it, marks the game `incomplete`. No player is added.
6. The two teams of the ESPN summary are the two teams of the NHL game that the observation key names. The parser checks that the summary lists two teams, and the refresh step maps an ESPN event to an NHL game, so a wrong map would store rows under the wrong game. A mismatch marks the game `incomplete`. Tracked in #35.

Status: `provisional` until every input was read after the last revisit (`REVISIT_AFTER_DAYS` of the archive design).
The inputs are the play-by-play, the shift chart, the newest boxscore revision, and the newest ESPN summary.
Then `reconciled` when every check passed, else `incomplete`.

## Refresh and backfill

- One refresh unit for each final game and source, with the boxscore rules: one transaction, stop after `MAX_UNIT_FAILURES`, abandon after the existing rule.
- A failed read of a boxscore, an event feed, or an ESPN page waits a day before the next try. `--retry-failed` reads it again at once, because a parser fix makes the wait pointless.
- A boxscore that the feed has not finalised is not a failed read. The feed adds the goalie `starter` field only when the game reaches `OFF`, so a game at `FINAL` gives `SourcePendingError`: the note names the game, no failed read is stored, and the next refresh reads it again.
- Revisit at the archive revisit days.
- Backfill: every stored final game from the 2014-15 season, newest season first, inside `--budget-seconds`.
- ESPN: each new final game, plus a sample of 150 regular season games of each season, chosen by the lowest SHA-256 of `season:game_id`, so one added game moves the sample by one game at most.
- ESPN to NHL game match: reuse the team and start-time match of the ESPN starter code.

## Tests

The list in the issue body is the acceptance list. Add these:

- `hypothesis` property test: for generated shift lists of 2 teams, the stints cover each player's merged time exactly once, and the sum of stint lengths equals the period length covered.
- An OT period of a regular season game and of a playoff game get the right `game_second`.
- An event with no `homeTeamDefendingSide` gets `attack_x_sign` NULL.
- `store rebuild --source nhl_pbp` gives tables equal to the first parse.
- `NhlGameModel.predict` gives the same result with the new tables empty and full.

## Delivery

1. Archive-backed parsers and tables, with fixtures for a modern game and a 2014-15 game. One pull request.
2. Stints and reconciliation. One pull request.
3. Refresh units and the backfill. One pull request.
4. The real backfill, and a report under `docs/research/` with the per-season count of `reconciled`, `provisional`, and `incomplete` games and the measured tolerances.

## Built as

Delivery step 1 shipped with these changes from the plan above:

- `pbp_roster (obs_id, game_id, player_id, team, position)` holds the roster of the play-by-play, because the stint step needs the position `G`.
- `shifts` is keyed on `(obs_id, row_no)`, where `row_no` is the place of the shift among the shift rows of the feed. The feed can repeat a shift, and the stint step merges the repeats.
- A derived row has a `parser` column, and a rebuild replaces the rows of one observation in place. The archive keeps the bytes, so the earlier parse is not lost. A payload that the rebuild refuses leaves no rows.
- `espn_skater_toi` is keyed on `(obs_id, espn_id)` and has no `nhl_id`. The ESPN athlete id is in the payload, so two skaters with one display name on one team stay apart. A rebuild must give the rows of a first parse of the same bytes, and an id from the player catalog of the day would change it. The reconciliation joins the ESPN id and name to the roster of the game when it reads.
- `pbp_events` has a `game_state` column, the `gameState` of the feed. A partial in-game feed then differs from a final one in the tables. The reconciliation step reads it for `event_status`.
- The observation key of `espn_summary` is the NHL game id, through `Reading.key`.
- The version is 11. Schema version 10 is the boxscore revision tables of #82.
- The tables `stints` and `event_status`, the view `latest_stints`, and the stint builder return with the reconciliation step that writes them. They have no writer in step 1.
- A parser refuses an empty feed, a payload for another game or event, a repeated event, player, or skater, a clock past its limit, and an id outside the integer range of the store. An event type with no entry in the role map keeps its type and no players, and the archived payload keeps the player keys for a later parser.
- `store rebuild --source nhl_pbp`, `nhl_shifts`, or `espn_summary` rewrites the rows of each archived observation. `--allow-refused` lets a stricter parser drop a payload that an earlier parser accepted.

## Calls made

- The shared archive of #82 instead of the `raw_payloads` table of the issue body, so there is one payload scheme.
- A schema version bump instead of DDL on connect, because a consumer open must not run DDL (#80). This changes the issue-body call ("additive tables need no version bump") for that reason.
- `attack_x_sign` NULL when the feed has no side, instead of a period-parity guess, so a wrong direction cannot reach a shot model.

Delivery step 2 shipped with these changes from the plan above:

- The version is 12. `stints` and `event_status` are new tables, and `latest_stints` and `latest_event_status` give the rows of the newest pair of observations. A pair is the newest play-by-play and the newest shift chart of a game. A refused newer fetch leaves no rows in these views.
- `stints` holds `home_goalies` and `away_goalies` as JSON arrays, like the skaters, in place of one goalie column for each side. An empty net is an empty array, and two goalies on the ice at once, which the feed can give, are both kept.
- `store reconcile [--game ID]` builds the stints and stores the status of each game that has a play-by-play or a shift chart. It reads stored rows only and makes no request. A game with no rows in one of the two is skipped and named. A game that raises a store error is named in `failed`, the other games still run, and the exit code is 1.
- `store coverage` counts the final games of each season by status and measures again, from the stored rows, each difference that a tolerance covers. A row counts at a strength when the summary or the stints show time there. A spread covers the settled games only, and the report names their count. It writes nothing, so the report of a backfill can be made again.
- The status is `provisional` until every input was read at or after the start of the game plus the last day of `REVISIT_AFTER_DAYS`, where the inputs are the play-by-play, the shift chart, the newest boxscore revision, and the newest ESPN summary. Then it is `reconciled` when every check passed, and `incomplete` otherwise.
- Checks 1, 2, 5, and 6 run on every game. Checks 3 and 4 use `TOI_TOLERANCE_S` and `STRENGTH_TOI_TOLERANCE_S`, which the backfill of delivery step 4 measured; the values are below.
- Four checks run beside the design list. `roster`: each player with a shift is in `pbp_roster` with a position code of C, L, R, D, or G, because the builder takes a goalie from the code G and counts any other player as a skater. `shift_lengths`: no shift ends before it starts, and a shift with no length is only counted. `game_state`: the play-by-play of a final game says FINAL or OFF, as one value, so a feed that was read in play cannot reconcile. `espn_teams` always leaves a note.
- A check fails when it checked nothing. The situation check fails when no event carries a situation code, and the player check fails when the newest boxscore revision is incomplete or mismatched. A pass of the situation check states how many events it read.
- A goal with no owner team counts under its own key, so the team check fails on it.
- `store rebuild` of a play-by-play, a shift chart, or an ESPN summary deletes the stints and the status that name its rows, and the next `store reconcile` makes them again.
- `store reconcile` writes the stints and the status of a game only after every check ran. A skipped game carries its reason. A named game that is skipped, or that reconciles to `incomplete`, exits 1, because neither has a usable row. A run over every game reports the counts and exits 0, so a game with bad inputs is not a fault of the run that found it.
- Check 5 accepts an event when the stint that owns it, or the stint that starts at its second, has at least the skaters and at least the goalies that the situation code gives. The first digit of the code is the away goalie, and the last digit is the home goalie, so a shift chart with no goalie shift cannot reconcile. A faceoff after a penalty ends takes the code of the players after the change. On the saved game, three faceoffs need this rule. Check 5 does not read a `game-end` or a `period-end` event, because the code of an end event can count the goalies as skaters (#403). It can also give the strength after the goal that ended the game: a power play goal in overtime leaves a 3-on-3 code on a second with four skaters (#511). It does read a `period-start` event, which #403 places with the events that fail at a stint boundary, a different cause.
- `event_status.notes` holds the result of every check.
- The ESPN team check (6) notes that it was skipped when no ESPN summary of the game is stored, and it fails when the newest summary was refused.
- A run of `store reconcile` for a game that raises a store error deletes the stints and the status of that game. No status means that the game is unknown, and the old status must not outlive inputs that no longer reconcile. A run that succeeds keeps the rows of the newest pair only, so the tables do not grow with each revisit.
- A game is settled when the play-by-play, the shift chart, the newest boxscore revision, and the newest ESPN summary were all read after the last revisit day.
  A game with no boxscore revision or no ESPN summary skips that input, so the missing input cannot hold the game unsettled.

Delivery step 4 ran the backfill and measured checks 3 and 4.
Two reports give the measurement: `docs/research/2026-11-29-pbp-shift-backfill.md` on 57 games of the copy store, and `docs/research/2026-12-01-pbp-shift-coverage.md` on the 16,268 final games of the shared store.

- `TOI_TOLERANCE_S` is 5. On the settled rows the 99th percentile of check 3 is 0 seconds over 574,875 lines, so the rule that set the constant keeps it at 5.
- `STRENGTH_TOI_TOLERANCE_S` is 5. The settled rows of the newest complete season, 2025-26, give a 99th percentile of 4 seconds at each strength, and one constant covers the three strengths. The settled rows of the older seasons give 36 to 343 seconds, because the ESPN summary disagrees with the shift chart by more there. A single value cannot describe both, so the constant takes the tight value and a game of an older season that the summary disagrees with stays `incomplete`, as a game beyond the shift count tolerance does. #407 holds the alternative of a per-era constant.
- `SHIFT_COUNT_TOLERANCE` is 1. The plain merged count of the stints equals `SHFT` on 62,109 of the 63,793 settled joined skater rows, and is within 1 on 63,684 of them. The value is empirical: the alternatives measured worse on the 57 games. Joining the two parts of a period break gives 1652 of 2046, so ESPN does not count a period split as one shift on most rows. A minimum shift length of 3 seconds gives 1951, and a gap of one second between windows gives 2039. The report gives the cause table and the rule table.
- The ESPN sample holds 1,895 games with a summary read, which is 1,902 reads. Of those games, 1,781 are settled and 1,780 gave a joined skater row and a built stint, so the tables measure 1,780 games. 84 joined skater rows did not join a player of the roster.
- The 2026-27 season holds 128 `provisional` games, because the last revisit of those games has not happened.
- On the 57-game copy, one game failed check 5 at two events. At the game-end event of overtime, the code `0550` counts no goalie and five skaters for each team, and the shift chart gives four skaters and one goalie for each team. Check 5 no longer reads that event. At a stoppage, the code `0531` says 5-on-3 and the shift chart gives 4-on-3, so check 5 still fails on that game.
- Check 3 reads the newest boxscore revision, not `skater_games.toi_seconds` as the text above names. A comparison of the two on 584,627 rows found no difference, and the revision is the row that the check can refuse when it is incomplete.
- `strength_of` subtracts the extra attacker of a team with no goalie, so a 6-on-5 window is even strength. A 5-on-4 window against a pulled goalie is even strength also, because the attacker is removed before the two counts compare.
- The wide run read and wrote the shared store, `~/.cache/hockey-model/real.db`. The earlier 57-game measurement ran on a copy, `.tmp/step4/store.db`.
- Three games of the 57 fail check 4 with `no single skater of the team has the name`. Two skaters of one team share the name `A. Johansson` in the boxscore, and the play-by-play holds the full first names. The join has only the boxscore name, so those three games stay `provisional`. Tracked in #386. The wide sample fails 42 games for the same cause.

Step 3 must keep the status in step with its inputs. The status depends on more than the key `(pbp_obs, shift_obs)` names: checks 1, 2, and 6 read the final score, the newest boxscore revision, and the newest ESPN summary. The key and the views do not name those, so a new boxscore revision, or a new ESPN fetch that is refused, leaves the old status in place until the next `store reconcile`. Step 3 keeps them in step this way: each refresh unit that writes a boxscore revision, a play-by-play, a shift chart, or an ESPN summary of a game calls `reconcile_game` for that game in the same transaction. The other option, to store the boxscore revision and the ESPN observation on `event_status` and name them in the views, adds two more key columns for what one call gives. Step 3 chooses the call, and its tests must show that a new boxscore revision changes a stored status.

Delivery step 3a shipped the refresh units of the play-by-play and the shift chart:

- A refresh step `events` follows the NHL step. One unit reads one final game and one source, in one transaction, with the rules of a boxscore read: a stop after three failed units in a row, a wait of a day after a failed read, and a known gap after the existing failure rule.
- A plain refresh reads the first copy of a game that started in the last `FIRST_READ_DAYS` (14) days. An older game with no events is the work of the backfill, in delivery step 3d (#369).
- The revisit days are `REVISIT_AFTER_DAYS` of the boxscore, and the due query takes the source. A revisit is bounded by `MAX_REVISITS` for each source, and the boxscore and the event steps share one revisit function.
- A read names the games that it skipped, as the boxscore read does: a known gap, and a game whose last read failed a day ago or less.
- The derive hook of each of the three units (boxscore, play-by-play, shift chart) writes the rows and then calls `reconcile_game` for the game, in the same transaction. A game that cannot reconcile has its stints and status removed, and the error goes to the notes of the report. The unit does not fail, because the bytes that it read are good and the archive keeps them. The events step reconciles a game with both reads and no status at the end of each refresh, so a game that failed is tried again and the notes name the cause until it works.
- An empty play-by-play or shift chart raises `SourcePendingError`. The unit turns it into a note and records no failed read, so two reads a day apart never make a known gap. A dead host still counts toward a gap. A pending feed does not count toward the stop after three failed units either, because the host answered, so three old games with an empty chart cannot stop the source for the newer games.
- The reconcile code runs under a savepoint. A fault that is not a store error rolls back its writes, removes the status of the game, and goes to the notes, so the boxscore read, which the model uses, commits whatever the reconcile code does. The next refresh reconciles the game again.
- A refresh reconciles at most `MAX_PENDING_RECONCILES` games with events and no status, and it stops when the time budget is spent.
- A failure of an event source, and a reconcile error, are notes of the report and not its errors. The model reads no event, so an outage of the shift chart host must not exit the refresh with 1 and stop the daily prepare before its backtest.

Delivery step 3b shipped the ESPN summary unit:

- A step `espn_summaries` follows the `events` step. It reads the summary of each final game of the last `FIRST_READ_DAYS` days that has no good read of the source `espn_summary`.
- A step `revisit_espn` follows it. It reads the summary of each final game again at the revisit days of `REVISIT_AFTER_DAYS`, because the host reports a different time on ice for a game after its last whistle: the stints of the games that the backfill read on the game night disagree with such a summary at a 99th percentile of 348 seconds.
  A game that the store compares against a summary of the game night is not settled, so the summary joins the play-by-play, the shift chart, and the boxscore revision in the settled rule.
- The ESPN event id of a game comes from the ESPN scoreboard of its game day (`espn_events.py`). One read of that scoreboard serves every game of the day. The store answers before the network does (`espn_stored.py`): a game whose newest summary read was not refused takes its event id from the URL of that read and asks for no scoreboard, and a scoreboard that the store read a day ago or less is parsed from its archived bytes (`BOARD_REUSE`). A stored read that the archive cannot return, or that does not parse, falls back to the network. A game whose summary waits or is a known gap therefore costs no scoreboard request, and the other cases cost one a day. The scoreboard is a unit of its own source, `espn_events`, which is an event source and a market source and has no derived rows, so a rebuild of the summaries never meets it. A scoreboard read follows the rules of a unit: a day that is a known gap, or whose last read failed a day ago or less, is not asked for, and neither case counts as a failed read. The match of a game to an event uses the team and start rule of the starter code (`START_TOLERANCE`) in `espn_match.py`. A reversed pair is another game, and two fitting events are an error that names them.
- An event with a team code that the maps do not know, such as an all-star game, is skipped and named in the notes, so it does not hide the NHL games of its day. Only a failed unit adds to the count of three failures, and a good scoreboard does not reset it. A skipped summary or day is named in a note, as in the events step.
- A game that the scoreboard of its day does not list is no failure. One note names the games (five ids, then a count), and the scoreboard is read again after a day, inside `FIRST_READ_DAYS`. When the scoreboard of a day fails, a second note counts the games that wait for it.
- The summary unit is the unit of the play-by-play and the shift chart (`event_unit.py`). It writes the rows under the NHL game id, as the key of the observation, and it reconciles the game in the same transaction. An ESPN summary with empty statistics, or no team entry, is a feed that is not published yet (`SourcePendingError`). Stat groups with no skater group are a changed format, and that counts as a failure.
- A failed or refused summary reconciles the game in the transaction that writes the failed observation (`Reading.on_failure`), so check 6 reads the refusal at once. This closes #367.
- A newer play-by-play or shift chart that was refused leaves a game with no good pair. `reconcile_game` then removes the stints and the status of the older pair with `forget_game`, so the tables match the views. A skipped scoreboard event names its event id and its day. The ESPN check says that a game with no stored summary has no matched event or no summary read yet, and the read note says that the check of an unmatched game stays skipped.
- The sample of 150 regular season games for each season is the work of the backfill (#369), because it reads games of past seasons. It shipped in delivery step 3d.

Delivery step 3c shipped the import of the plays that sportsbettr kept (sportsbettr#1422, #1448, #1455):

- sportsbettr keeps each play object of the feed in `nhl_plays` and one fetch time for each game in `nhl_play_fetches`. It keeps no top-level feed object: no map from a team id to a team, no home team, no roster, no game state, and one fetch for each game. The import therefore cannot rebuild the bytes of the feed.
- `hockey-model store import-sportsbettr --from PATH` opens the source read-only and immutable (`store/sportsbettr_source.py`). The source file is untrusted input: the reader refuses a source with a write-ahead log, a virtual table, a generated column, or a missing column, sets the SQLite limits and defensive mode, and turns a fault of one game (a play that is not JSON, nested too deep, or too large) into a reason for that game, so the games after it still import. One game is one transaction that starts with `BEGIN IMMEDIATE`, so a rerun resumes, and a game that is already in the store (the same source, key, fetch time, bytes, and parser) adds nothing.
- The archive payload is `{"plays": [...]}` in canonical form, and the parser is `sportsbettr_plays:1`. The URL is the feed URL of the game. The observation is an `nhl_pbp` observation, so the views and `store rebuild` serve it as they serve a native one, and a native read of the same game beats it in the views whatever the two fetch times are, because an import holds no roster. An import is the newest read of a game only when the game has no native read.
- `observations.fetched_at` holds the source fetch time, written through `iso_utc`, so the text order of `latest_event_observations` is the time order (sportsbettr#1455). A time with no timezone stops the import with an error that names the game. `observation_imports` (schema version 13) holds the import time and the source time as the source wrote it. The parser `sportsbettr_plays:1` names the origin.
- The rows have no owner team and no attack direction, and the game state is `UNKNOWN`. Each play keeps the id of its owner team (`details.eventOwnerTeamId`, and the column `event_owner_team_id` of the source), but the source holds no map from an id to a team and does not say which id is the home team, and the direction needs the home team. The import does not infer a team from a goal or from a table of team ids, because the source holds no such fact. The archive keeps the raw ids, so a later version of the parser can map them from the schedule of the store, and `store rebuild` applies it with no second import. Stints need a roster, so `store reconcile` builds none for an imported game, and the game has no status until a native read replaces the import. A goal with no owner team and a game state of `UNKNOWN` fail their checks, so no import can pass them. `store reconcile` does not list a game that only an import holds, and a game with an import and a native shift chart is skipped with a note that says the roster is missing. A refused observation is named with its error in that note.
- A game with plays and no fetch marker, a marker with no valid time, a marker with a time after the import, a marker whose count differs from the plays, plays over the size of one native read, a game with a damaged play, and a game id that is not ten digits stay in the source and are named in the report. Plays that the parser refuses are stored as a refused read with no rows and named in the report, and a rerun names them again. The command exits with 1 when any game is skipped or refused, and the JSON report lists each of them with its reason. The import never writes a time that the source did not give. The count of a marker is the count of plays that sportsbettr kept, and sportsbettr drops a play with no event id and logs a warning, so a count that matches proves that the import read all kept plays, and does not prove that the plays match the feed. A source with a write-ahead log or a rollback journal is refused, and the safest input is a copy that SQLite made with `sqlite3 data/cache.db ".backup /path/copy.db"`, because a file copy keeps a hot journal that an immutable open ignores. A native read that the parser refused hides an import that is ok, because the newest refusal wins, as it does for two native reads. A new version of the import parser is applied with `store rebuild`, which reads each import by the table `observation_imports` and not by the parser version that is stored, and not with a second import: the key of a stored import holds the parser, so a second import after a bump adds a second observation for each game.
- An import is no good read for `games_missing_events`, `reads_due`, and `games_pending_reconcile`: the refresh and the backfill read the game natively. The backfill (#369) must treat an imported game as a game with no good read.
- The real store of sportsbettr (2026-10-30) held 1,409,521 plays over 4,405 games, with one fetch marker for each game. The import gave 4,405 observations and 1,409,521 rows in 35 seconds, with no skipped and no refused game.

Delivery step 3d shipped the backfill of the events (#369):

- A backfill (`refresh --backfill-from DAY`) runs the step `event_backfill` (`store/refresh_event_backfill.py`) after the ESPN summary step. For each of the play-by-play and the shift chart, it reads every final game that started on the Eastern game day `DAY` or later and before the window of a plain refresh (`FIRST_READ_DAYS`), and that has no good read of the source, newest game first, inside `--budget-seconds`. A good read is an `ok` observation that a fetch of this package wrote. A game that an earlier run did not reach and an imported game have none, so both are read again. A game older than the window with an empty feed counts as a failed read toward a known gap, and it does not count toward the stop after `MAX_UNIT_FAILURES`, because the host answered (`Reading.settled`). Two such reads a day apart make the gap, and `--retry-skipped` reads it again. An empty feed of a game inside the window stays an expected absence, because the feed may not be published yet. The reads follow the rules of the boxscore backfill: one unit for each game and source, a stop after `MAX_UNIT_FAILURES`, and a known gap after the existing failure rule.
- The backfill does not retry known gaps by itself. A gap that the backfill read again would cost one request for each gapped game on every run, and a plain refresh reads only the last `FIRST_READ_DAYS` days, so a gap of an old game stays a gap until `--retry-skipped` reads it again. The count below shows how many games wait that way. A test pins both cases.
- Each refresh counts the final games with no good read of an event source, by source, in `events_unread` of the report. The count starts at `EVENT_FIRST_DAY` (2014-10-01) and stops before the window of a plain refresh, or at `--backfill-from` when the run gives one, so a game that no run reads is not in the count and zero means zero (#392). Neither the count nor a stop of the event reads decides `backfill_complete`. A stop shows in `timed_out` for a backfill and in `events_timed_out` for a plain refresh, in the notes, and in `events_unread`, and the next `--backfill-from` run goes on. The reconcile step has the same rule. The step runs last, so the model inputs take the time budget first.
- A plain refresh reads a slice of the event backlog too, when it gets `--events-budget-seconds` (#392). The read takes the same games as a backfill, newest first, and stops when the event budget runs out. A run of the daily prepare after the marker passes `--events-budget-seconds` (`EVENTS_BUDGET_S`, default 120), so the backlog falls one slice at a time without a backfill run. The event budget starts when the backlog step starts, so the model inputs before it do not spend it. One budget covers both sources, and the sources take turns: the source with the newest due game reads first, so a run that spends the budget on the play-by-play gives the shift chart the first turn on the next run. A source that reads first and leaves work behind goes second on the run after it, so neither source waits for the other to clear a whole season. The turn and the year follow the newest *due* game, not the newest unread game: a known gap and a game whose last read failed in the day before the run are skipped by the read (`due_event`), so they hold no turn. A source with no due game sorts last. `events_year` of the report, and the label of the progress step, name the season of the newest due game of the source that reads first. A known gap at the head of one source therefore does not freeze the year on that source's season (#395). A plain refresh that has no event budget reads no backlog game, as a report day did before #392.
- The backfill reads the ESPN summary of a sample of the regular season games of each season that is over. `espn_sample` chooses the 150 final regular season games of the season with the lowest SHA-256 of `season:game_id`, or all of them when there are fewer. A game that joins the season changes the sample by one game at most, and no Python version changes it. The backfill skips the sample, with a note, when a backfill read stopped before it read every window, because a season that is only partly stored gives a sample that the next run changes. A season is over from 1 July of its end year (`SEASON_OVER_MONTH`), because the regular season ends in April, and the games of a season that is not over change each week, and so would the sample. A season joins the sample only when `--backfill-from` is on or before the day its regular season opens, which is 1 October of its first year (`REGULAR_SEASON_OPENS`). The bound is the calendar and not the store, because a fresh backfill stores its first game at the first day: the earliest stored game of a season that the first day cuts in half is that day, which would pass a rule that reads the store. Every regular season from 2014-15 opens in October, so the production first day of `2014-10-01` keeps the 2014-15 season, and a first day of 2 October leaves it out. `SEASON_START_MONTH` belongs to the cohorts, which use it to assign a date to a season, so this bound is a constant of its own. A world tour can open a season before that bound, as the 2007-08 London games did on 29 September. One `MIN(start_utc)` over the regular season games of each season finds it, and the backfill then leaves that season out of the sample and adds a note that names the season, its opening day, and its bound. A September preseason game cannot move the sample, because the guard and the sample take regular season games only. One read state serves every season, so a refusing host stops the sample after `MAX_UNIT_FAILURES` requests in total, and it stops before a season as well as before a game. An old game that no scoreboard lists is a failed read of its own, under the URL `espn_summary://game/<game_id>/no-event`, and two such reads a day apart make a known gap, so the game costs no scoreboard request after that.
- The fixtures of game 2014020001 (play-by-play and shift chart of 2014-15) test the older feed shape through the backfill.
