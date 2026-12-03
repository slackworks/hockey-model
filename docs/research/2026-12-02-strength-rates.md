# Strength rates against the aggregate form (#41)

This report is exploratory. Earlier work inspected every scored season, so no result here promotes a feature.
Code commit: `db8ba29eda99`.
Method and pre-registration: [strength-rates.md](../design/strength-rates.md).
The numbers and the store fingerprint are in the JSON file beside this report.

## Result

A negative difference favors the first name. The rule reads 2022-23 through 2025-26.

- Goal forecasts against `v1`: supported.
- Goal forecasts against the `aggregate` control: not supported.
- Win probabilities, `strength_xg,rest`: not supported.
- Win probabilities, `xg_form,strength_xg,rest`: not supported.
- Win probabilities, `aggregate_xg,rest`: not supported.

Every `strength` result is for split rates with league mean class times. The split gives each team the same power play and penalty kill time. The `aggregate` control divides all the goals of a team by all its time, so it keeps how much of that time each team has. Rates with the class times of each team are not tested here (#57).

The split with league mean class times does not beat the control. The gain against `v1` is therefore not shown to come from the split.
No production feature changes.

## Settings chosen on the selection seasons

| Estimator | Window (games) | EV prior (s) | Special-teams prior (s) | Selection score |
| --- | --- | --- | --- | --- |
| `strength` | 82 | 116000 | 12000 | 3.80771 |
| `aggregate` | 41 | 144000 | 0 | 3.80673 |

- `strength` chose `window` = 82, at an end of its grid. A value outside the grid can score better, and this run did not try one.

## Goal forecasts

### Primary: 2022-23 through 2025-26 (5592 games)

| Estimator | Log score per game | Mean forecast | Mean observed | 80% coverage | Width |
| --- | --- | --- | --- | --- | --- |
| `v1` | 3.88031 | 3.150 | 3.076 | 0.892 | 4.48 |
| `strength` | 3.87275 | 3.111 | 3.076 | 0.888 | 4.41 |
| `aggregate` | 3.87178 | 3.080 | 3.076 | 0.887 | 4.38 |

| Paired difference | Mean and 95% interval |
| --- | --- |
| `strength_minus_v1` | -0.00755 [-0.01484, -0.00085] |
| `strength_minus_aggregate` | +0.00098 [-0.00280, +0.00514] |
| `aggregate_minus_v1` | -0.00853 [-0.01574, -0.00206] |

### All exploration seasons (13187 games)

| Estimator | Log score per game | Mean forecast | Mean observed | 80% coverage | Width |
| --- | --- | --- | --- | --- | --- |
| `v1` | 3.85956 | 2.993 | 2.992 | 0.881 | 4.27 |
| `strength` | 3.84773 | 2.987 | 2.992 | 0.881 | 4.26 |
| `aggregate` | 3.84667 | 2.972 | 2.992 | 0.881 | 4.25 |

| Paired difference | Mean and 95% interval |
| --- | --- |
| `strength_minus_v1` | -0.01182 [-0.01683, -0.00745] |
| `strength_minus_aggregate` | +0.00106 [-0.00143, +0.00357] |
| `aggregate_minus_v1` | -0.01288 [-0.01799, -0.00846] |

## Win probabilities

### Primary: 2022-23 through 2025-26 (5592 games)

The reference `xg_form,rest` has a log loss of 0.66809.

| Candidate | Log loss | Difference and 95% interval |
| --- | --- | --- |
| `strength_xg,rest` | 0.67044 | +0.00235 [+0.00072, +0.00391] |
| `xg_form,strength_xg,rest` | 0.66830 | +0.00021 [-0.00026, +0.00063] |
| `aggregate_xg,rest` | 0.66996 | +0.00187 [+0.00018, +0.00354] |

### All exploration seasons (13187 games)

The reference `xg_form,rest` has a log loss of 0.66851.

| Candidate | Log loss | Difference and 95% interval |
| --- | --- | --- |
| `strength_xg,rest` | 0.67047 | +0.00196 [+0.00092, +0.00299] |
| `xg_form,strength_xg,rest` | 0.66878 | +0.00027 [-0.00032, +0.00087] |
| `aggregate_xg,rest` | 0.66963 | +0.00112 [+0.00009, +0.00211] |

## Coverage

| Season | Scored | With strength totals | Fallback | Of them, no league values | `v1` without MoneyPuck | Reference features imputed | `other` time | Left out |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 20142015 | 0 | 1127 | 0 | 0 | 0 | 0 | 0.0228% | status incomplete: 192 |
| 20152016 | 1321 | 1123 | 0 | 0 | 0 | 0 | 0.0176% | status incomplete: 198 |
| 20162017 | 1317 | 1146 | 0 | 0 | 0 | 0 | 0.0210% | status incomplete: 171 |
| 20172018 | 1355 | 1150 | 11 | 0 | 1 | 1 | 0.0222% | status incomplete: 205 |
| 20182019 | 1358 | 1161 | 0 | 0 | 0 | 0 | 0.0117% | status incomplete: 197 |
| 20192020 | 1212 | 804 | 0 | 0 | 0 | 0 | 0.0332% | status incomplete: 408 |
| 20202021 | 952 | 457 | 0 | 0 | 0 | 0 | 0.0822% | status incomplete: 495 |
| 20212022 | 1401 | 890 | 24 | 0 | 1 | 1 | 0.0459% | no event status: 1, status incomplete: 510 |
| 20222023 | 1400 | 1121 | 0 | 0 | 0 | 0 | 0.0118% | status incomplete: 279 |
| 20232024 | 1400 | 1089 | 0 | 0 | 0 | 0 | 0.0163% | status incomplete: 311 |
| 20242025 | 1398 | 1035 | 0 | 0 | 0 | 0 | 0.0110% | no event status: 57, status incomplete: 306 |
| 20252026 | 1394 | 1096 | 0 | 0 | 0 | 0 | 0.0149% | no event status: 1, status incomplete: 297 |
| 20262027 | 0 | 159 | 0 | 0 | 0 | 0 | 0.0078% | no event status: 110, status incomplete: 45, status provisional: 130 |

## Reconciled and incomplete games

This comparison was added after the first scores, for a question of the review. It reads the play-by-play alone. Each cell is penalties per game / share of events with unequal skaters (games).

Over all seasons, a reconciled game has -0.63 penalties against an incomplete one, with a standard error of 0.07.

| Season | Reconciled | Incomplete |
| --- | --- | --- |
| 20142015 | 7.88 / 14.28% (1127) | 8.74 / 15.47% (192) |
| 20152016 | 8.03 / 14.47% (1123) | 8.65 / 15.47% (198) |
| 20162017 | 7.54 / 13.85% (1146) | 9.15 / 15.78% (171) |
| 20172018 | 7.37 / 13.85% (1150) | 8.29 / 15.71% (205) |
| 20182019 | 7.04 / 13.31% (1161) | 7.83 / 14.34% (197) |
| 20192020 | 6.86 / 13.79% (804) | 8.41 / 17.12% (408) |
| 20202021 | 6.26 / 12.73% (457) | 7.65 / 14.93% (495) |
| 20212022 | 7.29 / 13.43% (890) | 7.91 / 14.40% (510) |
| 20222023 | 7.68 / 14.43% (1121) | 8.07 / 14.23% (279) |
| 20232024 | 7.59 / 13.89% (1089) | 7.83 / 13.68% (311) |
| 20242025 | 6.95 / 12.09% (1035) | 7.13 / 11.71% (306) |
| 20252026 | 7.42 / 12.80% (1096) | 7.94 / 13.41% (297) |
| All | 7.40 / 13.63% (12199) | 8.03 / 14.65% (3569) |

## Limits

- The strength rates count goals. The `v1` form counts MoneyPuck expected goals, which come from the MoneyPuck model of today. The `aggregate` control isolates the split.
- Only reconciled games feed a rate. A season with many incomplete games has a thinner history.
- The MoneyPuck expected-goals model is today's model. MoneyPuck possibly trained it on games after the scored seasons, so results that use MoneyPuck data may look better than they would have then.
- Data from MoneyPuck.com.
- Class times are league means, so no forecast uses the penalties of its own game, and no team keeps its own special teams time.
