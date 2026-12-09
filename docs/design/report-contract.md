# The published report contract

## Problem

sportsbettr reads the `reports-DATE` release assets, because it cannot run the daily update.
The report JSON had no version and no schema.
A renamed field failed in the consumer with no signal.
A consumer that archives the forecasts as issued must tell a real change in the report from a broken one (#257).

## What is published

- `report-DATE.json` is the newest build of the day.
- `report-DATE-HHMMSSZ.json` is one build, named by its `generated_at` time. A published version is never replaced.
- `index-DATE.json` lists every build of the day, oldest first. A release from before the index lists only the builds after it, and its notes name the earlier builds.

The schemas are `src/hockey_model/daily_report.schema.json` and `src/hockey_model/report_index.schema.json`.
They sit in the package, so the wheel carries them and a consumer can read them from the installed package.
`additionalProperties` is false at every object level, so a new field forces a change to the schema file in the same commit.

## When `schema_version` changes

`schema_version` is an integer, and it starts at 1.
The version rises by one in a change that does one of these:

1. It removes a field or renames a field.
2. It changes the type of a field, or the set of values that an enumeration allows a consumer to read.
3. It changes the meaning of a field, such as the unit or the time basis.

A new field does not raise the version when the schema marks it optional, which means it is not in `required`.
The game field `win_interval` is the first such field (#212). The report always writes it, and a consumer reads a missing field as null.
A consumer that reads a version it does not know MUST stop and name the version.
`model.version` (#331) is optional in the schema, so it does not raise the version.
`model.artifact_id`, `model.provenance`, and the top-level `limitations` (#36) are optional too. `inputs_sha256` leaves them out.
The top-level `score_day` block is optional as well, and `inputs_sha256` leaves out its time, because a time of the store is not a number (#473).
A day with no game covers whether a good read happened, so the report publishes again when a failed read works, and an unchanged day keeps its build.
The publish step still refuses a build without it: `report-index` fails on a build with no `model.version`, before any upload.
A required field would raise the version, and then the index of a day in progress would fail on its next publish.
A change that raises the version MUST say so in `CHANGELOG.md`.

The schema holds `schema_version` as a constant.
A report with another version fails the check, so a raise needs a new schema file content in the same commit.
`inputs_sha256` covers `schema_version`, so a build with a new shape publishes again even when no input changed.

## Where the check runs

1. `daily` (the `write_report` function) builds the JSON, checks it against the schema, and only then writes a file. An invalid report exits non-zero, names the JSON path and the schema, and leaves no file.
2. `scripts/publish-daily-report.sh` runs `report-index`. That command checks the report again, and it checks the index before and after the new build. A failure stops the script before any upload.

## The index

An entry holds `file`, `generated_at`, `code_sha`, `fit_sha256`, `inputs_sha256`, and `schema_version`.
An entry also holds `model_version`, copied from `model.version`, so an approval can name the model of each build (#331).
`report_schema.version_file` names a build from its `generated_at` time, and it is the one place that does so.
The publish script reads the name from the output of `report-index`.
The script downloads the index that is already on the release, and adds the new build.
The script reads the release first, builds the index, and checks both version names before it uploads any file, so a name collision leaves no half-published build.
The `publish` job runs one at a time for each day (`hockey-model-publish-DAY`), because the index is a read-modify-write of one release asset.
A publish that waits behind another is replaced.
While the day has no release, the next hourly run builds and publishes that report again.
After the first puck drop, the newer build stands for the day and the replaced build leaves no entry in the index, because the gate publishes no report for a published day.
Only the script step holds the release token, and `uv` does not sync there.
A build that is listed under the same file name is replaced by its new entry, so a retry of one build is safe.
No other entry is dropped.
A release that was published before the index existed gets an index with the first build that follows.
Its older builds have no entry, because their files have no `schema_version` and fail the report schema.

A consumer picks the newest build before a cutoff with the `generated_at` field, and does not parse file names.

## The validator

The check uses `src/hockey_model/json_schema.py`, the same validator as the experiment registry (#119).
It matches a `pattern` against the whole string.
It refuses a schema with a keyword or a format that nothing enforces.
It refuses data that is not plain JSON, such as NaN.
The report schema writes timestamps as patterns, because the `date-time` format needs an optional package.

## The backtest files

`backtest-DATE.json` and `backtest-games-DATE.csv` are a public contract (#290).
Both have readers.
The JSON gives `live_features` to the prepare script and to a person who runs `fit`.
A consumer check joined the per-game rows of the CSV to market prices (#408).

The schema is `src/hockey_model/backtest_report.schema.json`.
The column list is `GAMES_CSV_COLUMNS` in `src/hockey_model/backtest_contract.py`, and the README names each column.
One `schema_version` covers both files, because one run writes them and a release holds them together.
The CSV has no version field of its own, so a consumer reads the version from the JSON of the same release.

The version starts at 1, and it rises by one in a change that does one of these:

1. It removes or renames a JSON field.
2. It changes the type of a JSON field, or the set of values that an enumeration allows, such as a new `runs[].name`.
3. It adds, removes, renames, or reorders a CSV column.
4. It adds a value of the CSV `run` column.
5. It changes the meaning of a field or a column, such as the unit or the time basis.

A new JSON field that the schema marks optional does not raise the version.
A new candidate feature does not raise the version: feature names are values of lists and keys of `validation`, and the schema does not enumerate them.
A change that raises the version MUST say so in `CHANGELOG.md`.

The check runs in these places.
`backtest` checks the report before it prints it or writes the CSV.
`scripts/publish-daily-report.sh` runs `backtest-check` before any release call.
`scripts/daily-prepare.sh` runs the same command on new files, before they replace the files of the day.
It also runs it on a prepared day, and rebuilds a day whose files fail it.
`scripts/daily-report.sh` runs it before it builds a report.
On refused files before the first puck drop, that script skips with exit code 0, because the next hourly prepare builds them again.
`backtest-check` exits 3 for files that do not match, and the scripts rebuild or stop on that code only.
A crash, a broken install, a schema that the validator refuses, and a file that the system refuses to read exit 2, because a rebuild takes hours and cannot fix them.
For the CSV, the check compares the header, the value count of each row, and the row count of each run with `runs[].games`.
That finds a cut file and most pairs of files from two runs.
It does not read the values, and two runs with equal counts pass.

A release from before version 1 has a JSON file with no `schema_version`.
It stays as published.

## Options not taken

- A schema in a separate file tree outside the package. The wheel would not carry it, and a consumer could not find the version that matches its install.
- A second validator for the report. One validator keeps one set of rules for patterns and formats.
