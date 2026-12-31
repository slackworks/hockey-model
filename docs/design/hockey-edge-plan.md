# Can a pregame forecast improve on the market?

Decision plan for [#78][78], 2026-12-31.

Start by preserving what a consumer could actually see before a game. Then test
whether goalie uncertainty or special-teams opportunities explain results beyond
the existing forecast. Either line of research can fail. A reproducible negative
result closes the experiment and leaves the production model alone.

The [December round](../research/2026-12-02-market-gap-round.md) found no clear
gain over the live model. The [strength experiment](../research/2026-12-02-strength-rates.md)
held power-play time constant across teams. The [ice-time
forecast](../research/2026-12-08-toi-forecast.md)
improved individual minute estimates, but its effect on game predictions is unknown.

## Sprint order

Keep all work in Backlog. P1 marks important work, P2 later extensions. Reserve
P0 for shipped failures and release blockers. Pick a ready group below, resolving
bugs first. A priority label does not override a dependency. Each group can take
several sprints. Start collection immediately, even while fixing historical data.

**1A** [#454][454] consumer handoff, [#258][258] later games, [#427][427] replay. Match an
observed build to its game
and cutoff. Replay a changed game and reject a late update. Keep collecting through the
last start.

**1B** [#512][512] end events, [#519][519] stale status, [#484][484] overtime, [#485][485] recent
games. Reconcile old and
new games consistently. Then run [#522][522] before using selected games for penalty estimates.

**1C** [#408][408] candidate export, [#521][521] rate audit, [#520][520] reliability. Reproduce
one historical
candidate from dated inputs. Distinguish reconstructed rows from observations. Compare
candidates on identical games.

**2A** [#45][45] goalie skill, then [#49][49] starter uncertainty and [#455][455] publication.
Show starter
calibration and downstream scores separately. Publish conditional scenarios only when
valid. [#437][437] extends the horizon later.

**2B** [#463][463] chance counts, then [#523][523] team minutes, then [#57][57] player effects.
[#523][523] needs [#522][522] and
[#521][521]. Establish a team baseline before adding players. Compare with [#41][41] and
[#426][426] as
strength data permit.

**2C** [#524][524] deployment after [#521][521], then [#481][481] and [#482][482]. Compare minute
shares and uncertainty with
[#55][55]. Require [#52][52] and [#53][53] for joint count forecasts.

**3** [#435][435] lines, [#436][436] availability, [#439][439] opponent, [#59][59] lineup.
Evaluate replacements with dated
lineups. Add [#525][525] after [#461][461]. Test [#526][526] after [#45][45], [#50][50] and
[#51][51].

**4** [#83][83] outcome definitions, [#52][52] joint uncertainty, [#458][458] score
distributions. Check total
probability, win consistency, calibration and settlement rules for each outcome before
consumer evaluation.

After the first wave, run 2A and 2B independently. Use 2C for the player extension.
Move a later prerequisite up when it becomes the next ready item. Keep [#378][378] and
[#419][419] ahead of any confirmation run. Avoid duplicate snapshot work in [#430][430] and
[#499][499] when strength inputs enter a prediction.

## Experiments and stopping rules

1. **Audit the sample.** Compare games with complete shifts against games with
   usable events but missing shifts. Report exclusions by team, season and status.
   If the penalty gap persists, use independently validated event counts where
   possible. Otherwise retain the fallback and label the affected estimates.
2. **Freeze the comparison.** Use 2024-25 and 2025-26 for spent-season exploration
   under [#408][408]. Fit only on prior observations. Record the feature list, baseline,
   cutoff, missing-input policy, uncertainty method and primary score before each
   run. Never select windows or thresholds on the reserved cohort.
3. **Measure the mechanism.** For goalies compare the existing guess with the
   weighted mixture of game probabilities across starter pairs. Collapse confirmed
   starts and exclude known absences. For penalties compare league time, team time
   and opponent-adjusted time with scoring rates fixed. Then test drawn and taken
   penalties by type. Forecast game states instead of using actual future states.
4. **Test incremental value.** Compare paired chronological log loss, calibration,
   coverage and uncertainty against the current model and the simpler alternative.
   Remove each feature family in turn. Keep raw Elo and the actual-starter and
   guess-run checks in the [promotion protocol](promotion-bar.md). Better component
   scores alone do not qualify a feature. Record failed and inconclusive trials.
5. **Publish safely.** For accepted inputs update snapshots, provenance, daily
   reports, model reports, schemas and tests together. Verify consumer replay and
   fallback behavior before switching reads.

## Applying the December Post Hockey research

Treat the December 31 changelog, Glossary & Methods, Badges and referee analysis
as hypotheses. Estimate decay locally. Pool weighted opportunities before dividing,
check for repeated shrinkage, and allow deployment to change faster than talent.
Test usage against the minutes available to a player's position and strength unit.
For [#525][525] control for draw zone, time since the draw, score, venue and competition.
For [#526][526] keep goalie identity out of team shot value ([#322][322]).

Defer faceoff dot and handedness to [#58][58]. Require [#37][37] before pooling turnovers
across recording eras. Revisit team icing pressure only if it adds information
beyond territorial measures. Skip individual icing and referee effects for now.

## Consumer handoff and decision

The producer owns forecasts and provenance. A separate consumer owns prices,
timing, fills and costs. Capture immutable builds, first observation times, true
starts and executable quotes. Count missing pairs without reading outcomes.
Keep historical restatements separate from as-issued forecasts.

Before confirmation, reconcile prior game use and register the frozen consumer
protocol, model version and game manifest under the [registry
rules](promotion-bar.md#consumer-records).
Respect the sample floor and avoid overlap with existing records. A consumer
test spends games even when its result is inconclusive.

Require a positive incremental model coefficient across its confidence interval
and better held-out log loss than the market alone. Check the reference sportsbook
separately. Evaluate executable returns after spread, fees, depth and slippage
with uncertainty. Missing execution evidence, insufficient power or a failed
comparison keeps the strategy in shadow mode. A positive study still requires
a separate activation decision.

[37]: https://github.com/slackworks/hockey-model/issues/37
[41]: https://github.com/slackworks/hockey-model/issues/41
[45]: https://github.com/slackworks/hockey-model/issues/45
[49]: https://github.com/slackworks/hockey-model/issues/49
[50]: https://github.com/slackworks/hockey-model/issues/50
[51]: https://github.com/slackworks/hockey-model/issues/51
[52]: https://github.com/slackworks/hockey-model/issues/52
[53]: https://github.com/slackworks/hockey-model/issues/53
[55]: https://github.com/slackworks/hockey-model/issues/55
[57]: https://github.com/slackworks/hockey-model/issues/57
[58]: https://github.com/slackworks/hockey-model/issues/58
[59]: https://github.com/slackworks/hockey-model/issues/59
[78]: https://github.com/slackworks/hockey-model/issues/78
[83]: https://github.com/slackworks/hockey-model/issues/83
[258]: https://github.com/slackworks/hockey-model/issues/258
[322]: https://github.com/slackworks/hockey-model/issues/322
[378]: https://github.com/slackworks/hockey-model/issues/378
[408]: https://github.com/slackworks/hockey-model/issues/408
[419]: https://github.com/slackworks/hockey-model/issues/419
[426]: https://github.com/slackworks/hockey-model/issues/426
[427]: https://github.com/slackworks/hockey-model/issues/427
[430]: https://github.com/slackworks/hockey-model/issues/430
[435]: https://github.com/slackworks/hockey-model/issues/435
[436]: https://github.com/slackworks/hockey-model/issues/436
[437]: https://github.com/slackworks/hockey-model/issues/437
[439]: https://github.com/slackworks/hockey-model/issues/439
[454]: https://github.com/slackworks/hockey-model/issues/454
[455]: https://github.com/slackworks/hockey-model/issues/455
[458]: https://github.com/slackworks/hockey-model/issues/458
[461]: https://github.com/slackworks/hockey-model/issues/461
[463]: https://github.com/slackworks/hockey-model/issues/463
[481]: https://github.com/slackworks/hockey-model/issues/481
[482]: https://github.com/slackworks/hockey-model/issues/482
[484]: https://github.com/slackworks/hockey-model/issues/484
[485]: https://github.com/slackworks/hockey-model/issues/485
[499]: https://github.com/slackworks/hockey-model/issues/499
[512]: https://github.com/slackworks/hockey-model/issues/512
[519]: https://github.com/slackworks/hockey-model/issues/519
[520]: https://github.com/slackworks/hockey-model/issues/520
[521]: https://github.com/slackworks/hockey-model/issues/521
[522]: https://github.com/slackworks/hockey-model/issues/522
[523]: https://github.com/slackworks/hockey-model/issues/523
[524]: https://github.com/slackworks/hockey-model/issues/524
[525]: https://github.com/slackworks/hockey-model/issues/525
[526]: https://github.com/slackworks/hockey-model/issues/526
