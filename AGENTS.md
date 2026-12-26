# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pybea-client` is a small, typed Python wrapper for the U.S. Bureau of Economic
Analysis (BEA) Data API (`https://apps.bea.gov/api/data`). The import package
is `pybea`, the client class `BEA`, the console script `bea`. It mirrors
[`eia-api`](https://github.com/hmorao95/eia-api) and
[`fred-api`](https://github.com/hmorao95/fred-api): one client class, pandas
DataFrames with an opt-in tidy shape and polars output, CSV/Excel/Parquet/JSON
export, incremental CSV updates and a python-fire CLI. There is no async
client (the sibling wrappers built alongside it have none, and BEA asks for
single-threaded requests).

Layout:

- `src/pybea/`: the package.
  - `__init__.py` re-exports the public names and defines `__version__`.
  - `client.py`: the `BEA` client, the limits and the byte and error meter;
    the only module that makes HTTP requests.
  - `exceptions.py`: `BEAError` (and wrapkit's `QuotaExhausted`, re-exported).
  - `query.py`: `DATASETS`, dataset names and query parameters.
  - `parsing.py`: BEA's answers (result objects and error objects).
  - `frames.py`: values, period labels, dates and the tidy shape.
  - `cli.py`: the Fire CLI, `main()` and `cli()`, the console-script entry
    point (`bea = "pybea.cli:cli"`).
  - `__main__.py` enables `python -m pybea`.
  `client` may import `exceptions`, `query`, `parsing` and `frames`, never
  `cli`.
- `tests/`: network-free pytest suite, one `test_<module>.py` per module,
  shared fakes in `tests/fakes.py` and fixtures in `tests/conftest.py`; the
  one test marked `live` is in `test_live.py` (deselected by default, skipped
  without `BEA_API_KEY`); `tests/fixtures/` holds small answers, described in
  `tests/fixtures/NOTICE.md`.
- `docs/`: Sphinx site (PyData theme, MyST).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
a PyPI dependency (`wrapkit>=0.11.3,<0.12`): logging and redaction, the throttle and
`RateLimit`, retries, the tidy frame and polars conversion, period parsing, the
incremental helpers, the file writer and the Fire helpers. `BEA` subclasses
`wrapkit.client.BaseClient`, which owns the session (`close`, `with`), the
timeout, the retries, the key's masking (`key_params`, `_register_secret` for
the upper-cased echo) and the request line. Fix shared bugs there, release it
to PyPI, then bump the requirement here.

What stays here: BEA's methods and datasets, the key handling, the byte and
error meter, BEA's error objects, value and period parsing, the variable and
dimension columns of the tidy shape, the incremental keys and the CLI.

## Setup

```bash
uv sync
uv run bea --help
```

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI runs the checks there by setting `UV_PYTHON` for the job. Keep that
variable.

The API needs a free UserID (registered by the user, by e-mail, at
<https://apps.bea.gov/API/signup/>) in the `BEA_API_KEY` environment
variable; the test suite does not need one (it sets a fake key). Never
register for a key, never ask a user for theirs, never read `.env` files and
never print environment variables.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # coverage >= 95%; versions agree
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

The docs build (warnings are errors) runs in `.github/workflows/docs.yml`; the
site deploys to GitHub Pages (https://hmorao95.github.io/pybea-client/) from
`main`. CI runs the tests on Python 3.12 and 3.13.

`uv run pytest -m live` runs one smoke test against the real API; it needs
`BEA_API_KEY` and skips without it. CI does not run it (no key is stored in
the repository).

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they validate `pyproject.toml` (validate-pyproject), check that
`uv.lock` matches it (uv-lock) and check the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

## The API, as found

Written on 2026-12-05 without a UserID, from the *BEA API For Data Retrieval
User Guide* (April 20, 2026) and its dataset appendices. One live request
was made (2026-12-05, with BEA's placeholder key): `GetDatasetList` with an
invalid UserID answers **HTTP 200** with error 1 ("Invalid Request - Invalid
API UserId.") in `Results.Error`, and echoes the key **upper-cased** in
`Request` (the client registers the key in both cases for redaction).
Everything else below is from the guide only.

- One endpoint; parameters `UserID`, `method`, `ResultFormat=JSON`, then
  `DatasetName` and the dataset's parameters. Several values are
  comma-separated. Names are case-insensitive (BEA echoes them upper-cased).
- Every answer is `{"BEAAPI": {"Request": {...}, "Results": ...}}`. The
  `Request` block echoes every parameter, **the UserID included**: the client
  never returns it. `Results` is one object, except for GDPbyIndustry, whose
  `Results` is a list of objects (handled by `_results`).
- Metadata lists: `Results.Dataset`, `Results.Parameter`,
  `Results.ParamValue` (keys `Key`/`Desc` in the guide's examples; NIPA's
  `TableName` values may use other keys, so the frames keep whatever comes).
- Data: `Results.Data` (one object per cell) and `Results.Notes`
  (`NoteRef`, `NoteText`). `DataValue` is text "formatted with commas" and
  may be blank; the regional tables use markers such as `(D)` and `(NA)`.
  They send such a cell as `DataValue` `0` with the marker in `NoteRef` (an
  answer kept in the tests of BEA's own client, `us-bea/beaapi`), so
  `_withheld` reads the marker there too. `(L)` is a small amount: its 0 stays.
  `TimePeriod` is `YYYY`, `YYYYQn` or `YYYYMx` (NIPA). GDPbyIndustry's rows
  carry `Year` and `Quarter` instead (from common knowledge of the API, not
  the guide); `_labels` builds `2024Q1` from `I`..`IV` or `1`..`4`. Its
  description column is spelled `IndustrYDescription`.
- BEA's own client also reads rows at `BEAAPI.Data`, beside `Results`, with the
  comment that IIP does this; not seen in an answer here. `_results` reads
  both. `APIDatasetMetaData` answers with `BEAAPI.Datasets` and no `Results`
  (from the code of BEA's client): `get_data` raises `BEAError` for an answer
  without a `Data` list.
- MNE rows do not repeat the request's `DirectionOfInvestment`,
  `Classification`, `OwnershipLevel` and `NonbankAffiliatesOnly` (columns as
  printed on BEA's page https://us-bea.github.io/beaapi/iTables_MNE.html), so
  `_add_selection` adds them from the request.
- A national accounts request always brings a whole table. `LineNumber` moves
  when BEA adds a line; `_follow_lines` renumbers the stored rows first.
- Errors: `Results.Error` with `APIErrorCode`, `APIErrorDescription` and
  sometimes `ErrorDetail.Description`, often with HTTP 200. `_api_error`
  also looks under `BEAAPI.Error`. Error 1 is an invalid UserID, 7 the
  lockout, 34 "GetParameterValuesFiltered not implemented on this dataset",
  204 a GDP-by-industry retrieval error.
- Limits (guide pages 4-5): 100 requests, 100 MB and 30 errors per minute per
  UserID; exceeding any locks the user out (currently one minute) with HTTP
  429, `Retry-After` (e.g. 59) and error 7.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through `BEA._request`, which adds the key and
  sends it with BaseClient's `_send`: it waits on `_BEAThrottle` (the request
  limit, plus the byte and error meter, passed to BaseClient as its
  `throttle`), retries, counts every answer (`_on_answer`) and raises
  `BEAError` (`_check`). Tests put a `FakeSession` underneath it; never hit
  the network in the default run.
- **Limits**: `BEA_LIMIT` is the only request limit; the per-minute byte and
  error limits are counted by `_Meter` (shared per host, like the throttle)
  through BaseClient's `_on_answer` hook, which sees every attempt, so
  retried attempts count too. An HTTP error status is counted there; a BEA
  error object in an HTTP 200 answer by `_check`. Do not count an answer
  twice.
- **Secrets**: the key travels as the `UserID` query parameter, so treat it as
  a secret: never log it, print it or write it to a file. The request line
  leaves the `key_params` out; BaseClient's `RedactFilter(_KEY_PARAMS)` on the
  package and HTTP loggers masks it as a safety net; transport errors are
  re-raised (same type) with the key masked and `from None`; an HTTP error is
  raised after the `except` block has ended, so that the original, with the key
  in its URL, is not attached as `__context__`; BEA error
  messages and non-JSON snippets are masked with `_mask`, before they are cut;
  `repr(BEA())` only says whether a key is set. Tests cover each of these; keep
  them.
- **No response cache**: nothing is stored on disk; every call goes to the
  API. The only memo is the per-client, in-memory metadata (`_memo`).
- **Terms**: keep BEA's notice ("This product uses the Bureau of Economic
  Analysis (BEA) Data API but is not endorsed or certified by BEA.")
  verbatim in the README (`## Data and terms`),
  the docs index, the `_Cli` docstring (`bea --help`) and `bea version`; a
  test checks it.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- `tests/conftest.py` clears wrapkit's shared throttle state
  (`wrapkit.testing`'s `wrapkit_fresh_throttles`) and the meters for every
  test and sets a fake `BEA_API_KEY` except for the live test.
- `FakeSession` answers from `tests/fixtures` by method and dataset, or from a
  queue of canned responses. The `clock` fixture
  fakes `time.monotonic` and the sleeps.
- CLI tests call `_Cli` methods directly, or drive Fire with
  `fire.Fire(cli._Cli, command=[...])`; they patch `pybea.cli.BEA`.
- Add tests for every new behavior; keep coverage at 95% or more.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, BEA's public-domain
terms, the required non-endorsement notice and the credit line are stated, and
nothing that BEA's terms forbid redistributing is committed or shipped in the
package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  produced them. Write them for that reader.
- Base public text on the final code and on facts you checked. Lead with the
  behaviour a user sees, or the problem being fixed, then the implementation.
  Spell functions, files and parameters exactly as the code does.
- Leave out discarded approaches, intermediate edits, the tools and local
  commands used, branch or draft status and the session's history, unless the
  reader needs them to follow the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what CI cannot show, such as a run against the live
  API or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before finishing, reread each text you changed as a reader without the
  session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and departures from this guide.
- Number the findings and order them from most to least severe. Cite the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of it, and do not hold human authors to rules meant only for
  agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `src/pybea/__init__.py`,
  `CITATION.cff`, the README citation and `uv.lock` (`uv lock`); commit,
  push, wait for CI; then `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- A published GitHub release publishes to PyPI as `pybea-client`:
  `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI Trusted
  Publishing, no token) runs on `release: published`, from the release tag, and
  first checks that the tag, `pyproject`, `CITATION` and `__version__` versions
  agree. It needs the `pypi` environment and the PyPI trusted publisher.
