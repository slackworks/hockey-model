# Strength rates against the aggregate form (#41)

This report is exploratory. Earlier work inspected every scored season, so no result here promotes a feature.
Code commit: `e465aa15da13`.
Method and pre-registration: [strength-rates.md](../design/strength-rates.md).
The numbers and the store fingerprint are in the JSON file beside this report.

## Result

A negative difference favors the first name. The rule reads 2022-23 through 2025-26.

- Goal forecasts against `v1`: supported.
- Goal forecasts against the `aggregate` control: not supported.
- Win probabilities, `strength_xg,rest`: not supported.
- Win probabilities, `xg_form,strength_xg,rest`: not supported.
- Win probabilities, `aggregate_xg,rest`: not supported.

The control has one class and the same estimator, and the split does not beat it. The gain against `v1` therefore does not come from the strength split.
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

| Season | Scored games | Fallback games | Games with strength totals | Left out |
| --- | --- | --- | --- | --- |
| 20152016 | 1321 | 0 | 1123 | status incomplete: 198 |
| 20162017 | 1317 | 0 | 1146 | status incomplete: 171 |
| 20172018 | 1355 | 11 | 1150 | status incomplete: 205 |
| 20182019 | 1358 | 0 | 1161 | status incomplete: 197 |
| 20192020 | 1212 | 0 | 804 | status incomplete: 408 |
| 20202021 | 952 | 0 | 457 | status incomplete: 495 |
| 20212022 | 1401 | 24 | 890 | no event status: 1, status incomplete: 510 |
| 20222023 | 1400 | 0 | 1121 | status incomplete: 279 |
| 20232024 | 1400 | 0 | 1089 | status incomplete: 311 |
| 20242025 | 1398 | 0 | 1035 | no event status: 57, status incomplete: 306 |
| 20252026 | 1394 | 0 | 1096 | no event status: 1, status incomplete: 297 |

## Limits

- The strength rates count goals. The `v1` form counts MoneyPuck expected goals, which come from the MoneyPuck model of today. The `aggregate` control isolates the split.
- Only reconciled games feed a rate. A season with many incomplete games has a thinner history.
- The MoneyPuck expected-goals model is today's model. MoneyPuck possibly trained it on games after the scored seasons, so results that use MoneyPuck data may look better than they would have then.
- Data from MoneyPuck.com.
- Class times are league means, so no forecast uses the penalties of its own game.
