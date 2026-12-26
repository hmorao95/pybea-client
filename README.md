# pybea-client
*This project is independent and not affiliated with or endorsed by the U.S. Bureau of Economic Analysis (BEA).*
*It was built to make research data extraction from the U.S. Bureau of Economic Analysis (BEA) less burdensome and more reproducible: every request is rate-limited and logged.*

[![CI](https://github.com/hmorao95/pybea-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pybea-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pybea-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pybea-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/pybea-client.svg)](https://pypi.org/project/pybea-client/)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pybea-client)](https://github.com/hmorao95/pybea-client/releases)
[![Downloads](https://static.pepy.tech/badge/pybea-client/month)](https://pepy.tech/projects/pybea-client)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)

A small, typed Python wrapper for the U.S. Bureau of Economic Analysis (BEA)
[Data API](https://apps.bea.gov/api/): the National Income and Product
Accounts (NIPA), GDP by industry, the regional accounts, international
transactions (ITA), the international investment position (IIP), trade in
services and every other BEA dataset with data rows, as pandas or polars
DataFrames.

This product uses the Bureau of Economic Analysis (BEA) Data API but is not
endorsed or certified by BEA.

- Lists the datasets, each dataset's parameters and the values those take
  (`GetDatasetList`, `GetParameterList`, `GetParameterValues`,
  `GetParameterValuesFiltered`).
- Fetches any dataset (`GetData`), with helpers for NIPA, GDPbyIndustry,
  Regional, ITA, IIP, IntlServTrade and IntlServSTA.
- Parses `TimePeriod` (`2024`, `2024Q3`, `2024M07`) into a `date`, values
  with comma thousands into floats, and markers such as `(D)` or `(NA)` into
  NaN with the marker kept in a `flag` column.
- Turns BEA's error objects (sent in the JSON body, sometimes with HTTP 200)
  into a clear `BEAError`, and raises one for an answer with neither data nor an
  error message, such as that of `APIDatasetMetaData`, which this package does
  not read.
- Keeps within BEA's per-minute limits on requests, data and errors, so a
  script never trips BEA's lockout (see Request limits).
- Exports to CSV, Excel, Parquet or JSON, and keeps a long CSV current with
  new and revised rows. Stores nothing on disk by itself.

You need a free BEA UserID (a 36-character key): register with your e-mail
address at <https://apps.bea.gov/API/signup/>. The wrapper reads it from the
`BEA_API_KEY` environment variable (or a constructor argument). The key travels
in the query string, so it is masked as `***` in every log line, error message
and `repr`. Only a client that replays a
[wrapkit](https://github.com/hmorao95/wrapkit) snapshot (`WRAPKIT_SNAPSHOT=replay`
and the folder in `WRAPKIT_SNAPSHOT_DIR`) needs no key, since it sends no request.
BEA repeats the key in its answers. The package requires wrapkit 0.11.3 or
later, which masks it there; earlier versions stored it in the snapshot.

## Install

Requires Python 3.12 or later.

```bash
pip install pybea-client      # or: uv add pybea-client
```

With polars output:

```bash
pip install "pybea-client[polars]"      # or: uv add "pybea-client[polars]"
```

The import name is `pybea` and the console script `bea` (after `uv add`,
`uv run bea --help`).

To work on the code instead, you need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/hmorao95/pybea-client.git
cd pybea-client
uv sync
```

## Usage from Python

```python
from pybea import BEA

bea = BEA()  # reads BEA_API_KEY from the environment

# Discover
bea.datasets()  # NIPA, ITA, Regional, ...
bea.parameters("NIPA")  # TableName, Frequency, Year
bea.parameter_values("NIPA", "TableName")  # T10101, T20600, ...
bea.parameter_values_filtered("Regional", "LineCode", TableName="SAINC1")

# Fetch
bea.nipa("T10101", frequency=["A", "Q"], year=[2023, 2024])
bea.gdp_by_industry(1, frequency="Q", year=2024, industry="ALL")
bea.regional("CAINC1", line_code=3, geo_fips="DE", year=2024)
bea.ita("BalGds", area_or_country="China", frequency="A", year=[2023, 2024])
bea.iip("FinAssetsExclFinDeriv", component="Pos", frequency="A", year=2024)
bea.intl_serv_trade("AllServiceTypes", "Imports", "AllAffiliations", "Germany", 2024)
bea.intl_serv_sta("Mofas", "AllForeign", "RetailTrade", "India", 2023)

# Any dataset, with BEA's parameter names
bea.get_data("NIUnderlyingDetail", TableName="U20305", Frequency="Q", Year=2024)

# Files
bea.to_csv("gdp.csv", "NIPA", TableName="T10101", Frequency="Q", Year=2024)
bea.update_csv("gdp.csv", "NIPA", TableName="T10101", Frequency="Q", Year=2024)
```

Several values can be a list, a set, a NumPy array, a pandas Series or another
collection (sent comma-joined) or a comma-separated string; an empty collection
raises `ValueError`.
A helper's `None` arguments are not sent, so BEA's defaults apply.

### Default shape

`get_data` and the helpers keep BEA's columns as they come (`TableName`,
`SeriesCode`, `LineNumber`, `LineDescription`, `TimePeriod`, `METRIC_NAME`,
`CL_UNIT`, `UNIT_MULT`, `DataValue`, `NoteRef` for NIPA; other datasets have
their own), with four changes:

- a parsed `date` column first: the first day of the period (`2024Q3` gives
  1 July 2024, `2024M07` 1 July 2024, `2024` 1 January 2024). GDPbyIndustry
  rows carry `Year` and `Quarter` (`I` to `IV`) instead of `TimePeriod`;
- `DataValue` as float64, with comma thousands parsed (`"24,563,101"`), and a
  `flag` column after it holding the marker where the value is not a number:
  `(D)` (suppressed), `(NA)` (not available), `(NM)`, `...` and so on. The
  regional tables send such a cell as `0` with the marker in `NoteRef`: it is
  NaN with the marker in `flag` too. A `0` with `(L)`, BEA's marker of a small
  amount, stays 0 (the marker is in `NoteRef`). A blank value without a marker
  is NaN with no flag;
- `UNIT_MULT` as an integer;
- `NoteRef` always there: BEA leaves it out when no row of the answer has a
  note, and it is then empty.

The footnotes come in `frame.attrs["notes"]`, a dict of `NoteRef` to text
(for NIPA, the table title and revision date).

**Units and `UNIT_MULT`.** Values are returned as BEA publishes them, in the
unit of `CL_UNIT`; `UNIT_MULT` is the base-10 exponent of their multiplier and
is **not applied**. A NIPA value of `24563101` with `UNIT_MULT` 6 is
24,563,101 million dollars; multiply by `10 ** UNIT_MULT` for dollars. Keeping
the published numbers avoids float noise and keeps them comparable with BEA's
tables.

**Multinationals and direct investment (`MNE`).** BEA's rows do not say whether
they are inward or outward, for majority-owned or all affiliates, or by the
country of the parent or of the ultimate owner. The frame therefore repeats what
was asked for, in lower case, in four more columns:
`DirectionOfInvestment`, `Classification`, `OwnershipLevel` and
`NonbankAffiliatesOnly` (empty for a parameter that was not given).

### Tidy output

Pass `tidy=True` (or `--tidy` on the command line) for the long shape the
sibling wrappers share, plus BEA's own columns at the end:

| Column | Type | Content |
|---|---|---|
| `date` | `datetime64[ns]` | Period start |
| dimensions, e.g. `table_name`, `line_description`, `geo_fips`, `area_or_country` | string | BEA's descriptive columns, snake_case |
| `frequency` | string | BEA's `Frequency` where sent (ITA: `A`, `QSA`, `QNSA`), otherwise `A`, `Q` or `M` from the period |
| `variable` | string | The series code: `SeriesCode` (NIPA), `TimeSeriesId` (ITA, IIP, services), `Code` (Regional), `SeriesID` (MNE), `TableID` (GDP by industry) |
| `value` | float64 | The number; markers and blanks are NaN |
| `unit` | string | `CL_UNIT` |
| `unit_mult` | Int64 | `UNIT_MULT`, not applied |
| `flag` | string | The marker (`(D)`, `(NA)`, ...) where `value` is NaN |
| `note_ref` | string | `NoteRef` (see `frame.attrs["notes"]`) |
| `data_value_unformatted`, `table_column_display_order`, `table_row_display_order` | string | MNE only: the value as text without thousands separators, and the cell's place in BEA's table |

`TimePeriod`, `Year` and `Quarter` are dropped (the `date` and `frequency`
carry them). Rows are sorted by the dimensions, then `date`.

### Polars

Pass `as_polars=True` for a polars DataFrame (`pip install "pybea-client[polars]"`).

## Command line

```bash
bea version                                   # version and BEA's notice
bea datasets
bea parameters NIPA
bea parameter-values NIPA TableName
bea parameter-values-filtered Regional LineCode --filters '{TableName: SAINC1}'

bea nipa T10101 --frequency A,Q --year 2023,2024 --tidy
bea regional CAINC1 3 --geo-fips 10001,10003 --year 2024 --out de.csv
bea ita --indicator BalGds --area-or-country China --frequency A
bea gdp-by-industry 1 --frequency Q --year 2024 --industry ALL --out gdpind.parquet
bea get-data NIUnderlyingDetail --params '{TableName: U20305, Frequency: Q, Year: 2024}'
bea update-csv gdp.csv NIPA --params '{TableName: T10101, Frequency: Q, Year: 2024}' --tidy
```

Every command that prints a table takes `--out FILE` (`.csv`, `.xlsx`,
`.parquet` or `.json`); a bare file name goes into `outputs/`. FIPS codes keep
their leading zeros (`--geo-fips 01000`). `--log-level debug` and
`--log-file bea.log` work with any command. An expected error (missing key,
BEA error, limit reached) prints `Error: ...` with the key masked and exits
with code 1.

## Request limits

BEA's [API user guide](https://apps.bea.gov/api/_pdf/bea_web_service_api_user_guide.pdf)
(April 20, 2026, pages 4 and 5; read 5 December 2026) sets three limits per
UserID:

- **100 requests per minute**,
- **100 MB of data retrieved per minute**,
- **30 errors per minute**.

Exceeding any of them locks the user out for the timeout period (currently one
minute): BEA answers HTTP 429 with a `Retry-After` header and error code 7
("Request Denied - exceeded Requests per minute quota"). BEA may block users
who try to exceed or circumvent the limits. The client keeps within all three:

- Requests are spaced to the request limit, one every 0.6 s
  (`pybea.BEA_LIMIT`, a wrapkit `RateLimit(per_minute=100)`). All clients in
  one process share the budget. `requests_per_second=None` (the default) means
  the limit's rate; a slower rate is allowed, a faster one raises
  `wrapkit.http.RateLimitError`.
- Bytes received and errors (HTTP error answers and BEA error objects, retries
  included) are counted over a rolling 60 seconds. Before each request, if
  100 MB (`MAX_BYTES_PER_MINUTE`, counted as 10^8 bytes) or 30 errors
  (`MAX_ERRORS_PER_MINUTE`) were reached, the client raises
  `QuotaExhausted` and sends nothing; the message says when to retry.
- 429, 500, 502, 503 and 504 answers and dropped connections are retried up to
  four times; a numeric `Retry-After` (59 s on a lockout) is waited out in
  full, up to 120 s.
- Separate processes do not coordinate: two scripts running at once with one
  UserID share BEA's limits but not the client's counts.

BEA also asks users to:

- send requests one at a time (the client is synchronous and single-threaded);
- follow the [release schedule](https://www.bea.gov/news/schedule) and not
  automate pulls of data that have not changed: run `update_csv` after a
  release, not on a timer;
- not overuse the special values `ALL` and `X`: use them on one parameter at
  most.

## Incremental updates

`update_csv(path, dataset, **params)` (CLI `update-csv`) writes the whole
extract on the first run. Later runs upsert on the row key: BEA's code and
period columns in the default shape, or the dimensions, `variable` and `date`
in the tidy shape, the table code included, so one file can hold several tables.
New rows are added, revised values (and flags) overwritten,
and stored rows that the fetch no longer covers kept. Labels such as
`LineDescription` are compared, not keyed, since BEA rewords them; so is MNE's
`DataValueUnformatted`, which repeats the value. MNE's two display orders are
left out of the key too, unless rows cannot be told apart without them. When BEA
adds a line to a national accounts or fixed assets table, the stored series below
it take their new `LineNumber` in the periods the request covers, and a stored
line the table no longer has for a series is removed there, with a warning in the
log. The update is wrapkit's `update_frame`: the file is sorted by the key
(`date` last in the tidy shape) and has the same bytes on every run. Use the same
`tidy` setting on every run: a stored file of the other shape raises
`wrapkit.incremental.SchemaChangeError` instead of mixing rows.
`new_observations(existing, dataset,
**params)` returns the new and revised rows without writing a file; what
`update_csv` corrects or removes among the stored rows is in its log only.

One MNE file can hold several selections (direction, classification, ownership
level, affiliates), since its rows name them. A file from version 0.3.0 or
earlier does not: `update_csv` still updates it, without those columns and with
a warning, so use it for one selection only, or delete it and fetch it again.

Up to version 0.3.0, a regional cell that BEA withholds was stored as 0 with an
empty flag. The next `update_csv` of such a CSV makes every one of them missing,
with the marker in the flag column, also in the rows the request does not cover;
a warning in the log counts those.
The [changelog](https://github.com/hmorao95/pybea-client/blob/main/CHANGELOG.md)
shows how to find and correct them in any file without a new request.

Up to version 0.2.0, `update_csv` stored a revised MNE value as a second row.
The next update of such a file replaces both rows with the fetched one if the
request covers them. If it does not, `update_csv` raises a `ValueError` and
writes nothing, because the file does not say which value is current: request
every year and series the file holds, or delete the file and start again.

## Logging

The library logs to the `pybea` logger and stays silent until a handler is
attached. Requests go out at `DEBUG` without the key; one line per fetch at
`INFO`. The key is also masked as `***` in the URLs that `urllib3` logs.

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pybea.cli:cli`.

```text
src/pybea/
  __init__.py         Public package interface for `pybea`.
  __main__.py         Run the command-line interface as `python -m pybea`.
  cli.py              Command-line interface: the `bea` console script and
                      `python -m pybea`.
  client.py           Client for the U.S. Bureau of Economic Analysis (BEA)
                      Data API.
  exceptions.py       Exceptions raised by `pybea`.
  frames.py           Turning BEA's data rows into DataFrames (no HTTP).
  parsing.py          Reading BEA's JSON answers: rows, results and error
                      objects (no HTTP).
  query.py            Dataset names and query parameters of the BEA Data API
                      (no HTTP).
tests/
  __init__.py         Tests for pybea (never the network, but for the
                      live-marked test).
  conftest.py         Shared pytest fixtures for the whole suite.
  fakes.py            Fakes shared by the tests: a fixture-backed session and a
                      recording clock.
  test_cli.py         Tests for `pybea.cli`: the Fire commands and the entry
                      point.
  test_client.py      Tests for `pybea.client`, on a fake session (never the
                      network).
  test_exceptions.py  Tests for `pybea.exceptions`.
  test_frames.py      Tests for `pybea.frames`: values, period labels and
                      dates.
  test_init.py        Tests for `pybea` itself: constants, the BEA notice and
                      the versions.
  test_live.py        One test against the real BEA API.
  test_main.py        Tests for `pybea.__main__` (`python -m pybea`).
  test_parsing.py     Tests for `pybea.parsing`: BEA's answers and error
                      objects.
  test_query.py       Tests for `pybea.query`: dataset names and query
                      parameters.
  fixtures/           Recorded or synthetic answers; NOTICE.md gives their
                      source.
docs/                 Sphinx site.
```

<!-- docs-layout-end -->

## Documentation

A Sphinx documentation site lives under `docs/`: installation, a usage guide,
the layout, the API reference generated from the docstrings and the
changelog. CI builds it on every push and pull request
([Docs workflow](https://github.com/hmorao95/pybea-client/actions/workflows/docs.yml),
warnings are errors) and publishes it to
<https://hmorao95.github.io/pybea-client/> from `main`. To build it locally:

```bash
uv sync --group docs
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

## Development

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests
uv run mypy
uv run ty check
uv run pytest                    # network-free; coverage >= 95%
uv run pytest -m live            # one real request; needs BEA_API_KEY
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

See `AGENTS.md` in the source repository for the conventions.

## Changelog

See `CHANGELOG.md` in the source distribution.

## Citation

If you use this wrapper in your work, please cite it (see
`CITATION.cff` in the source distribution):

> Morão, H. (2026). *pybea-client* (v0.4.1) [Software].
> https://github.com/hmorao95/pybea-client

Credit the data as set out in Data and terms.

## Data and terms

The MIT License covers this code only, not the data.

This product uses the Bureau of Economic Analysis (BEA) Data API but is not
endorsed or certified by BEA.

Data: U.S. Bureau of Economic Analysis, via the
[BEA Data API](https://apps.bea.gov/api/). BEA data are works of the U.S.
federal government, in the public domain in the United States. Suggested
citation:

> U.S. Bureau of Economic Analysis, "<table>", <release date> (accessed
> <date>).

for example: U.S. Bureau of Economic Analysis, "Table 1.1.1. Percent Change
From Preceding Period in Real Gross Domestic Product", November 26, 2026
(accessed December 5, 2026). For NIPA the table title and its revision date
are in `frame.attrs["notes"]`.

API use is subject to the
[BEA API Terms of Service](https://apps.bea.gov/API/_pdf/bea_api_tos.pdf)
(an undated PDF; read 5 December 2026):
applications using the API should display the notice above prominently (this
package shows it in this README, the documentation and `bea version`); the BEA
name may be used to identify the source of the data, not to imply endorsement;
content must not be modified or falsely represented while still claiming BEA
as the source; and BEA may block users who try to exceed or circumvent the
request limits.

The test fixtures are small BEA answers (some taken from BEA's user guide,
some built in its documented shape); see
[tests/fixtures/NOTICE.md](https://github.com/hmorao95/pybea-client/blob/main/tests/fixtures/NOTICE.md).

This project is not affiliated with or endorsed by BEA.
