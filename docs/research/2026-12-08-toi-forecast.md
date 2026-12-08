# Ice time forecast against the last game and the last ten games (#55)

This report is exploratory. Earlier work read every scored season, so no result here promotes a model.
Code commit: `95dc6300962b`.
Method and pre-registration: [toi-forecast.md](../design/toi-forecast.md).
The numbers and the store fingerprint are in the JSON file beside this report.

## Result

The rule reads the primary seasons, 2022-23 through 2025-26.
A series is supported when the 95% interval of the model minus each baseline is below 0 in mean absolute error (MAE).

- `all`: supported.
- `ev`: supported.
- `pp`: supported.
- `sh`: supported.

No live feature changes.

## Settings chosen on the selection seasons

The selection reads 2016-17 through 2021-22 only.

| Series | Half-life (games) | Prior (games) | Selection MAE (s) | Skater games |
| --- | --- | --- | --- | --- |
| `all` | 3 | 0.5 | 116.45 | 273375 |
| `ev` | 3 | 0.5 | 115.72 | 201863 |
| `pp` | 3 | 0 | 45.75 | 201863 |
| `sh` | 5 | 0 | 37.82 | 201863 |

- `pp` chose `prior` = 0, at an end of its grid.
- `sh` chose `prior` = 0, at an end of its grid.

## Scores

A negative difference favors the first name. All scored seasons are 2016-17 through 2025-26, and they include the selection seasons.

### Primary seasons: `all`

5592 games, 201274 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 114.68 | 6.4460 | 84.0% | 395.6 |
| `last_game` | 142.00 | 6.6614 | 84.0% | 489.6 |
| `last_10` | 118.21 | 6.4740 | 83.8% | 407.2 |
| `scaled` | 113.73 | 6.4402 | 84.4% | 395.6 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -27.32 [-28.10, -26.44] | -0.2154 [-0.2230, -0.2080] |
| `model_minus_last_10` | -3.53 [-3.83, -3.23] | -0.0280 [-0.0307, -0.0255] |
| `scaled_minus_model` | -0.95 [-1.15, -0.75] | -0.0058 [-0.0075, -0.0044] |

### Primary seasons: `ev`

4341 games, 156249 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 112.61 | 6.4059 | 82.5% | 377.5 |
| `last_game` | 144.19 | 6.6520 | 82.4% | 482.5 |
| `last_10` | 115.81 | 6.4317 | 82.6% | 389.5 |
| `scaled` | 111.43 | 6.3967 | 83.0% | 377.6 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -31.57 [-32.51, -30.67] | -0.2460 [-0.2554, -0.2374] |
| `model_minus_last_10` | -3.20 [-3.54, -2.86] | -0.0258 [-0.0287, -0.0227] |
| `scaled_minus_model` | -1.18 [-1.50, -0.84] | -0.0092 [-0.0121, -0.0062] |

### Primary seasons: `pp`

4341 games, 156249 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 44.70 | 5.3444 | 42.7% | 140.4 |
| `last_game` | 55.58 | 5.5255 | 41.9% | 171.2 |
| `last_10` | 45.39 | 5.3546 | 42.7% | 141.9 |
| `scaled` | 43.71 | 5.3260 | 43.2% | 140.6 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -10.88 [-11.35, -10.43] | -0.1811 [-0.1906, -0.1728] |
| `model_minus_last_10` | -0.69 [-0.80, -0.58] | -0.0102 [-0.0127, -0.0077] |
| `scaled_minus_model` | -0.99 [-1.23, -0.73] | -0.0183 [-0.0238, -0.0124] |

### Primary seasons: `sh`

4341 games, 156249 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 37.11 | 5.1216 | 42.4% | 114.9 |
| `last_game` | 46.62 | 5.2964 | 42.0% | 140.5 |
| `last_10` | 37.61 | 5.1315 | 42.4% | 116.5 |
| `scaled` | 36.84 | 5.1168 | 42.7% | 115.0 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -9.51 [-9.86, -9.14] | -0.1748 [-0.1827, -0.1663] |
| `model_minus_last_10` | -0.49 [-0.56, -0.42] | -0.0099 [-0.0116, -0.0082] |
| `scaled_minus_model` | -0.27 [-0.44, -0.08] | -0.0048 [-0.0092, -0.0001] |

### All scored seasons: `all`

13187 games, 474649 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 115.71 | 6.4559 | 83.8% | 397.7 |
| `last_game` | 143.01 | 6.6696 | 84.0% | 492.2 |
| `last_10` | 119.35 | 6.4845 | 83.7% | 409.2 |
| `scaled` | 114.67 | 6.4491 | 84.2% | 397.7 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -27.30 [-27.87, -26.67] | -0.2137 [-0.2199, -0.2070] |
| `model_minus_last_10` | -3.64 [-3.83, -3.45] | -0.0286 [-0.0304, -0.0269] |
| `scaled_minus_model` | -1.04 [-1.17, -0.90] | -0.0067 [-0.0079, -0.0055] |

### All scored seasons: `ev`

9949 games, 358112 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 113.90 | 6.4144 | 82.6% | 382.1 |
| `last_game` | 145.24 | 6.6564 | 82.6% | 486.7 |
| `last_10` | 117.63 | 6.4442 | 82.5% | 394.0 |
| `scaled` | 112.78 | 6.4051 | 83.0% | 382.1 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -31.34 [-31.96, -30.74] | -0.2420 [-0.2472, -0.2368] |
| `model_minus_last_10` | -3.73 [-3.99, -3.50] | -0.0298 [-0.0319, -0.0278] |
| `scaled_minus_model` | -1.12 [-1.32, -0.90] | -0.0093 [-0.0109, -0.0075] |

### All scored seasons: `pp`

9949 games, 358112 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 45.22 | 5.3524 | 43.5% | 142.1 |
| `last_game` | 55.89 | 5.5249 | 42.7% | 172.8 |
| `last_10` | 46.04 | 5.3649 | 43.4% | 143.8 |
| `scaled` | 44.44 | 5.3375 | 43.9% | 142.7 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -10.67 [-11.01, -10.35] | -0.1724 [-0.1788, -0.1667] |
| `model_minus_last_10` | -0.82 [-0.90, -0.73] | -0.0125 [-0.0141, -0.0106] |
| `scaled_minus_model` | -0.78 [-0.94, -0.61] | -0.0149 [-0.0187, -0.0112] |

### All scored seasons: `sh`

9949 games, 358112 skater games.

| Estimator | MAE (s) | Log score | 80% coverage | Width (s) |
| --- | --- | --- | --- | --- |
| `model` | 37.47 | 5.1291 | 43.0% | 116.5 |
| `last_game` | 47.00 | 5.3025 | 42.4% | 142.3 |
| `last_10` | 38.03 | 5.1402 | 42.9% | 118.0 |
| `scaled` | 37.27 | 5.1255 | 43.1% | 116.9 |

| Paired difference per game | MAE (s), 95% interval | Log score, 95% interval |
| --- | --- | --- |
| `model_minus_last_game` | -9.53 [-9.81, -9.26] | -0.1734 [-0.1795, -0.1677] |
| `model_minus_last_10` | -0.56 [-0.60, -0.50] | -0.0111 [-0.0122, -0.0099] |
| `scaled_minus_model` | -0.20 [-0.32, -0.09] | -0.0036 [-0.0067, -0.0008] |

## Slices of the primary seasons

Each slice reads earlier games only. The MAE columns are in seconds.

### `all`

| Slice | Skater games | `model` | `last_game` | `last_10` | `model` minus `last_game` | `model` minus `last_10` |
| --- | --- | --- | --- | --- | --- | --- |
| Forwards | 133508 | 109.03 | 134.89 | 112.07 | -25.84 [-26.64, -24.97] | -3.04 [-3.33, -2.77] |
| Defence | 67766 | 125.83 | 156.01 | 130.31 | -30.26 [-31.39, -28.89] | -4.50 [-4.94, -4.08] |
| Role change | 17214 | 132.21 | 172.44 | 140.41 | -37.89 [-40.54, -34.77] | -7.82 [-8.87, -6.77] |
| Sparse history | 4091 | 144.45 | 159.56 | 147.87 | -15.00 [-18.28, -11.86] | -2.66 [-4.60, -0.68] |
| Traded | 10023 | 128.54 | 145.30 | 139.80 | -16.94 [-20.05, -13.45] | -10.86 [-12.33, -9.51] |

### `ev`

| Slice | Skater games | `model` | `last_game` | `last_10` | `model` minus `last_game` | `model` minus `last_10` |
| --- | --- | --- | --- | --- | --- | --- |
| Forwards | 103633 | 106.19 | 135.61 | 108.91 | -29.41 [-30.31, -28.45] | -2.72 [-3.07, -2.38] |
| Defence | 52616 | 125.25 | 161.07 | 129.41 | -35.88 [-37.14, -34.71] | -4.16 [-4.66, -3.65] |
| Role change | 13365 | 126.06 | 166.80 | 137.04 | -40.23 [-43.16, -37.31] | -10.67 [-12.23, -9.26] |
| Sparse history | 3223 | 128.50 | 148.24 | 135.38 | -20.63 [-24.27, -17.18] | -6.22 [-8.49, -3.64] |
| Traded | 7735 | 119.04 | 145.16 | 129.40 | -26.04 [-29.09, -22.65] | -10.48 [-12.51, -8.84] |

### `pp`

| Slice | Skater games | `model` | `last_game` | `last_10` | `model` minus `last_game` | `model` minus `last_10` |
| --- | --- | --- | --- | --- | --- | --- |
| Forwards | 103633 | 50.86 | 63.62 | 51.58 | -12.77 [-13.34, -12.21] | -0.72 [-0.86, -0.58] |
| Defence | 52616 | 32.58 | 39.75 | 33.21 | -7.18 [-7.56, -6.85] | -0.63 [-0.73, -0.53] |
| Role change | 13365 | 42.62 | 51.80 | 44.30 | -9.13 [-10.17, -8.11] | -1.49 [-1.82, -1.14] |
| Sparse history | 3223 | 36.68 | 39.99 | 37.72 | -3.59 [-4.72, -2.40] | -1.08 [-1.38, -0.79] |
| Traded | 7735 | 35.09 | 39.60 | 36.94 | -3.49 [-4.57, -2.48] | -1.73 [-2.05, -1.39] |

### `sh`

| Slice | Skater games | `model` | `last_game` | `last_10` | `model` minus `last_game` | `model` minus `last_10` |
| --- | --- | --- | --- | --- | --- | --- |
| Forwards | 103633 | 28.73 | 35.70 | 29.04 | -6.97 [-7.23, -6.66] | -0.30 [-0.36, -0.24] |
| Defence | 52616 | 53.61 | 68.12 | 54.49 | -14.52 [-15.08, -13.94] | -0.88 [-0.99, -0.76] |
| Role change | 13365 | 39.85 | 48.38 | 40.75 | -8.33 [-9.21, -7.37] | -0.88 [-1.12, -0.66] |
| Sparse history | 3223 | 22.12 | 23.88 | 22.57 | -1.86 [-2.43, -1.17] | -0.41 [-0.57, -0.27] |
| Traded | 7735 | 36.35 | 38.99 | 37.37 | -1.59 [-2.58, -0.44] | -0.77 [-1.02, -0.54] |

## Data coverage

| Season | Games | Skater games | With a strength split | Team games scaled | Of them, outside 15 to 19 skaters |
| --- | --- | --- | --- | --- | --- |
| 2016-17 | 1317 | 47409 | 41253 (87.0%) | 2634 | 0 |
| 2017-18 | 1355 | 48780 | 41400 (84.9%) | 2710 | 0 |
| 2018-19 | 1358 | 48888 | 41796 (85.5%) | 2716 | 0 |
| 2019-20 | 1212 | 43631 | 28943 (66.3%) | 2424 | 0 |
| 2020-21 | 952 | 34252 | 16444 (48.0%) | 1904 | 0 |
| 2021-22 | 1401 | 50415 | 32027 (63.5%) | 2802 | 0 |
| 2022-23 | 1400 | 50381 | 40342 (80.1%) | 2800 | 0 |
| 2023-24 | 1400 | 50389 | 39194 (77.8%) | 2800 | 0 |
| 2024-25 | 1398 | 50321 | 37258 (74.0%) | 2796 | 0 |
| 2025-26 | 1394 | 50183 | 39455 (78.6%) | 2788 | 0 |

## Limits

- Every forecast is conditional on the player dressing. The report does not say who plays (#436).
- The `scaled` estimator reads the list of skaters who did dress. A forecast does not know that list before a game, so `scaled` is not a pregame result.
- The team targets are league means. No forecast uses the penalties of its own game, and no team keeps its own special teams time (#57).
- A game with no usable stints is missing data for `ev`, `pp`, and `sh`. Most overtime games from 2020-21 are in that group (#403), so those three series do not score them.
- The position of a player is the newest stored one.
- Many skater games hold exactly 0 seconds in `pp` and `sh`, and the interval of a truncated normal never holds an exact 0. One spread also serves every role of a position group. The coverage of those two series is therefore far from 80%, and their spread is a poor measure of the doubt about one skater.
- The count score with this exposure, and joint draws across a roster, need the count model (#53) and shared draws (#52). This report does not measure them.
