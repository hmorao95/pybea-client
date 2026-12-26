# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.4.1] - 2026-12-26

### Changed

- Require wrapkit 0.11.3 or later (`wrapkit>=0.11.3,<0.12`; it was `>=0.11`).
  Earlier versions store BEA's answers, and the key that BEA repeats in them,
  unmasked in a snapshot. pip kept such a version when only this package was
  upgraded.

### Fixed

- A client that replays a wrapkit snapshot (`WRAPKIT_SNAPSHOT=replay`) needs no
  API key. It stopped with "No BEA API key configured", although a replay sends
  nothing, so a reader who had the snapshot of a data build still had to
  register for a key. Without a snapshot, or while one is recorded, a missing
  key gives the same error as before.
- Blanks and line breaks around the key are removed, from the argument and from
  `BEA_API_KEY`. A key read from a file together with its line break was sent
  with it, and was not masked where BEA repeats it in its answer. A key with a
  line break inside is masked there too. A key of blanks only counts as none.
- An HTTP error no longer carries the key. The text of the
  `requests.HTTPError` was masked, but the original error, with the full address
  and the key in it, stayed attached as `__context__`, so a program that stores
  or sends errors with their context passed the key on.
- The error for an answer that is not JSON quotes its first 120 characters. A
  key that ran over that limit was cut before it was masked, and its first part
  showed.

**Check your snapshots before you pass them on.** BEA repeats the key in its
answers, and a snapshot stores the answers. Two kinds of snapshot hold the key:
those recorded with wrapkit 0.11.2 or earlier (`pip show wrapkit` gives the
version), whatever the key looked like, and those recorded with a key that had a
line break at its end or inside. This lists the files that hold the key and does
not print it (set `BEA_API_KEY` to the key used for the recording, and replace
`snapshot` by your folder):

```python
import os
from pathlib import Path

key = os.environ["BEA_API_KEY"].split()[0].upper().encode()
for file in Path("snapshot").rglob("*"):
    if file.is_file() and key in file.read_bytes().upper():
        print(file)
```

If it lists a file, delete the folder and record the snapshot again with this
version, which installs wrapkit 0.11.3 or later. Recording into the same folder
does not help: the old files stay in it. If the snapshot was already passed on,
register for a new key and stop using the old one.

## [0.4.0] - 2026-12-26

### Fixed

- **Regional data (county, state and metropolitan areas): a cell that BEA
  withholds was returned as the number 0.** BEA sends a suppressed cell (`(D)`)
  or one that is not available (`(NA)`) as `DataValue` `0` with the marker in
  `NoteRef`; the marker was only looked for in `DataValue`, so the value was 0
  and `flag` empty, in every output and in every version up to 0.3.0. The value
  is now missing and the marker is in `flag`, for every dataset that marks a
  cell this way. Other capital letters in brackets, such as `(NM)`, are read
  the same way, though only `(D)` and `(NA)` have been seen in an answer. A 0
  without a marker stays 0, and so does a 0 marked `(L)` alone, BEA's marker of
  a small amount. A value other than 0 is kept, whatever its note.
  **Files that already hold these zeros:** they are the rows whose value is 0
  and whose `NoteRef` (`note_ref` in the tidy shape) holds a marker in brackets
  other than `(L)`. The next `update_csv` that brings rows corrects all of
  them: those its request covers are among the rows it returns, and a warning
  in the log counts the others. Outside the request nothing else about a value
  changes, except that a missing value with such a marker gets it in `flag`. Any
  CSV can also be corrected without a new request, as below. Sums and averages
  taken over such rows must be computed again.

  ```python
  import pandas as pd

  value, note = "DataValue", "NoteRef"  # tidy: "value", "note_ref"
  df = pd.read_csv("county.csv", dtype=str, keep_default_na=False)
  marker = df[note].str.extract(r"(\((?!L\))[A-Z]+\))", expand=False)  # not (L)
  hidden = pd.to_numeric(df[value]).eq(0) & marker.notna()
  df.loc[hidden, "flag"] = marker[hidden]
  df.loc[hidden, value] = ""
  df.to_csv("county.csv", index=False, lineterminator="\n")
  ```
- `update_csv` with several tables of the national accounts or of fixed assets
  in one file: a series that stands on the same line of two tables, such as
  gross domestic product on line 1 of tables 1.1.1 and 1.1.2, was stored only
  under the table updated last, and `new_observations` did not report it as new
  for the other. `TableName` is now part of the row key. No figure was lost
  (the series is the same in both tables), only the other table's row.
  **Files that hold several tables:** run `update_csv` once more for each table
  and period, and the missing rows come back.
- When BEA adds a line to a table of the national accounts or of fixed assets,
  the series below it get other line numbers. `update_csv` then stored each of
  them a second time, next to the rows with the old number and the old value,
  and `new_observations` called them new. The stored rows now take the fetched
  line numbers, also where a series stands on two lines. A stored line that the
  table no longer has for that series and period is removed, with a warning in
  the log that counts such rows and names the first ones; the series keeps its
  value for that period on the line the table has now. Periods the request does
  not cover keep the old line number. No stored file is known to be affected:
  the last such change known (September 2025) is older than the first release.
- `update_csv` in the default shape stopped with `SchemaChangeError` when the
  stored rows had no `NoteRef` column and the fetched ones had, or the reverse.
  BEA leaves the column out of an answer in which no row has a note, for
  instance one year of one county. The default shape now always has `NoteRef`,
  empty where BEA sends none; a stored file without the column gets an empty
  one at its next update. Nothing needs to be fetched again.
- `update_csv` on the MNE dataset with another direction of investment,
  classification, ownership level or selection of affiliates in the same file
  silently replaced the figures of the first one: BEA's rows carry the same
  codes and do not repeat these parameters. MNE results now name them in four
  more columns, `DirectionOfInvestment`, `Classification`, `OwnershipLevel` and
  `NonbankAffiliatesOnly` (`direction_of_investment` and so on in the tidy
  shape), which are part of the row key, so the selections stay apart.
  **MNE files of version 0.3.0 or earlier** have no such columns. They still
  update as before, with a warning, and must be used for one selection only.
  A file that was updated with more than one selection holds figures of both
  and does not say which: delete it and fetch each selection again.
- An answer with neither data nor an error message, such as that of the
  `APIDatasetMetaData` dataset, gave an empty table. It now raises `BEAError`.
  An answer with an empty `Data` list is still an empty table.
- Rows that BEA sends beside `Results` instead of inside it are now read. BEA's
  own Python client handles the international investment position (`iip`) this
  way; without this, such an answer gave an empty table and `update_csv` did
  not write the file. Whether BEA still answers this way is not confirmed: if
  `iip` gave you an empty table, run the request again.
- Accented letters in the names of an answer that is not UTF-8 came out as the
  replacement character `\ufffd`. Such an answer is now read as Windows-1252.
  BEA's own Python client reports answers of this kind; whether BEA still sends
  them, and for which datasets, is not known. A stored file with such a character
  gets the right name at the next `update_csv` that covers the row.
- When BEA lists several errors, or gives the reason under another key than the
  documented ones, `BEAError` said only "unknown error" or left the reason out.
  The message now holds every reason BEA sends.
- A parameter given as a pandas Series or Index, a NumPy array, a generator or
  the keys of a dict was sent to BEA as its printed text. It now counts as a
  list of values. An empty list (or other empty collection) was sent as an empty
  parameter; it now raises `ValueError` before any request.

## [0.3.0] - 2026-12-24

### Fixed

- `update_csv` on the MNE dataset (direct investment and multinationals)
  stored a revised value as a second row next to the old one, and
  `new_observations` reported it as a new row even with
  `include_revisions=False`. MNE rows repeat the value in
  `DataValueUnformatted`, which was part of the row key; it is now compared
  as a value. `TableColumnDisplayOrder` and `TableRowDisplayOrder` left the
  key too, so a change in BEA's table layout does not add rows; they stay in
  it only when the fetched rows cannot be told apart without them.
  **Files that already hold both rows:** the next `update_csv` whose request
  covers them leaves one row with the current value. If the request does not
  cover them, it raises a `ValueError` and writes nothing, because the file
  does not say which value is current: request every year and series the file
  holds, or delete the file and run `update_csv` again.
- The tidy shape of MNE had the value among its dimensions, so the rows of a
  series were sorted by value instead of by date. `data_value_unformatted`,
  `table_column_display_order` and `table_row_display_order` now come last,
  after `note_ref`. Stored tidy files keep their column order and update as
  before.

### Changed

- `update_csv` now runs on wrapkit's shared update,
  `wrapkit.incremental.update_frame`, instead of chaining its steps here. What
  it adds, keeps and returns is unchanged, and so are the empty-fetch handling
  and the CLI's status line, but:
  - the CSV is written through `wrapkit.io.write_frame` instead of
    `DataFrame.to_csv`, so the same extract has the same bytes on every run
    and operating system (`\n` line endings);
  - the first run's file is now sorted by the row key (`date` last in the
    tidy shape), as later runs already were (it used to keep the fetch
    order);
  - a stored file with other columns (the other shape) raises
    `wrapkit.incremental.SchemaChangeError` instead of being merged into a
    mixed file.

## [0.2.0] - 2026-12-19

### Changed

- The first release on PyPI: `pip install pybea-client` (or
  `uv add pybea-client`). A published GitHub release now publishes to PyPI
  (`publish.yml`, Trusted Publishing, after checking that the tag and the
  versions agree); the docs deploy to GitHub Pages
  (<https://hmorao95.github.io/pybea-client/>) from `main`; CI runs the tests
  on Python 3.12 and 3.13 and spell-checks `docs/` too.
- The README's "Data and terms" says the BEA API Terms of Service are an
  undated PDF and when they were read.
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Every answer the client
  receives is now recorded with its time and hashes, and the client can record
  and replay snapshots; files written through `wrapkit.io.write_frame` are now
  the same bytes on every run and OS (CSV with `\n` line endings).
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `BEA` is built on wrapkit's `BaseClient` (`wrapkit.client`), which now
  provides the session handling, the timeout, the retries, the masking of
  the key in logs and errors, and the request log line. The constructor,
  methods, return values, exceptions and their messages, `repr`, the limits
  (requests, bytes and errors a minute) and the CLI are unchanged: every
  answer, retried ones included, still counts towards the byte and error
  limits, now through BaseClient's `_on_answer` hook rather than a
  `requests` response hook. Small differences:
  - the client can be closed (`close()`, or a `with` block), which closes a
    session it created; assigning `session` closes that session too;
  - the client has `user_agent`, `retries` and `connect_timeout`
    attributes;
  - a caller's session that still carries requests' own User-Agent
    (`python-requests/...`) sends the client's instead; a session with any
    other User-Agent keeps it;
  - a transport error, re-raised with the key masked as before, keeps the
    `request` and `response` of the original.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Code moved to the standard wrapper layout: `core.py` is split into `client.py` (`BEA`, the limits and the meter), `exceptions.py` (`BEAError`), `query.py` (`DATASETS`, dataset names and parameters), `parsing.py` (BEA's answers), `frames.py` (values, periods and the tidy shape) and `cli.py` (the Fire CLI). The console script now targets `pybea.cli:cli`, and `pybea.__version__` gives the version. Public imports from `pybea` and the `bea` command are unchanged.
- Renamed to `pybea-client` (was `bea-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- wrapkit now comes from PyPI.
- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.1.0).
- Lock refreshed; soupsieve 4.x (security fixes).
- Maintenance: pre-commit hooks are pinned to commit SHAs and also check
  `pyproject.toml`, `uv.lock` and the GitHub workflows; `.editorconfig`, a
  pull-request template and "Writing for human readers" and "Code review"
  sections in `AGENTS.md` are added. No change to the package.

### Security

- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows get a read-only token by default (the Pages deploy job
  alone can write), and Dependabot waits seven days before proposing a
  new release.
- wrapkit is now required at `>=0.5,<0.6` (was `>=0.4,<0.5`, locked at
  0.4.0) for its security fixes. Excel output (`to_excel`, `--out` with
  an `.xlsx` file) stores API text that starts with `=`, in cells and
  column names, as text instead of a live formula that ran when the file
  was opened. The console and `--log-file` handlers mask the API key in
  records from loggers below `pybea` too. A CLI error outside the expected
  ones prints its traceback masked and exits 1, instead of reaching
  Python's own handler, which printed it unmasked.

## [0.1.0] - 2026-12-05

### Added

- `BEA` client for the BEA Data API: `datasets`, `parameters`,
  `parameter_values`, `parameter_values_filtered` and `get_data`, with
  helpers `nipa`, `gdp_by_industry`, `regional`, `ita`, `iip`,
  `intl_serv_trade` and `intl_serv_sta`.
- Default shape (BEA's columns, a parsed `date`, numeric `DataValue`, a
  `flag` for markers such as `(D)`, integer `UNIT_MULT`, footnotes in
  `attrs["notes"]`) and the shared tidy shape (`tidy=True`); polars output.
- `BEAError` for BEA's error objects, also those sent with HTTP 200.
- Request limits: `BEA_LIMIT` (100 requests a minute), and rolling 60-second
  counts of bytes (100 MB) and errors (30) that raise `QuotaExhausted`
  before a request could trip BEA's lockout.
- `to_csv`, `to_excel`, `to_parquet`, `to_json`, `update_csv` and
  `new_observations`.
- `bea` command line (python-fire), including `bea version` with BEA's
  notice.

[Unreleased]: https://github.com/hmorao95/pybea-client/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/hmorao95/pybea-client/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/hmorao95/pybea-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pybea-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pybea-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/pybea-client/releases/tag/v0.1.0
