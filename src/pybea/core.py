"""
Client and helpers for the U.S. Bureau of Economic Analysis (BEA) Data API.

BEA serves its statistics (the National Income and Product Accounts, GDP by
industry, the regional accounts, international transactions, the international
investment position, trade in services and more) through one endpoint,
``https://apps.bea.gov/api/data``. Every request is an HTTP GET carrying a
``UserID`` (a free 36-character key), a ``method`` and ``ResultFormat=JSON``:

  * ``GetDatasetList``, ``GetParameterList``, ``GetParameterValues`` and
    ``GetParameterValuesFiltered`` describe the datasets, their parameters and
    the values those take;
  * ``GetData`` returns the numbers of one dataset as ``Data`` rows, with
    ``Notes`` (footnotes) that the rows point to through ``NoteRef``.

BEA reports errors in the JSON body (``Results.Error.APIErrorCode`` and
``APIErrorDescription``), sometimes with HTTP 200; :class:`BEA` turns them into
:class:`BEAError`. Values arrive as text formatted with commas, and suppressed
or missing cells carry markers such as ``(D)`` or ``(NA)``: they become NaN,
with the marker kept in a ``flag`` column.

BEA limits each UserID to 100 requests, 100 MB of data and 30 errors a minute,
and locks a user who exceeds any of them out for a minute. :class:`BEA` spaces
requests to the request limit and counts bytes and errors over a rolling 60
seconds, raising :class:`~wrapkit.http.QuotaExhausted` before a request that
could trip the lockout. Nothing is stored on disk: every call goes to the API.

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

This product uses the Bureau of Economic Analysis (BEA) Data API but is not
endorsed or certified by BEA.

Data source (free key required):
    https://apps.bea.gov/api/

Example:
    >>> from pybea import BEA
    >>> bea = BEA()  # reads BEA_API_KEY from the environment
    >>> bea.datasets()
    >>> bea.nipa("T10101", frequency="Q", year=[2023, 2024], tidy=True)
    >>> bea.regional("CAINC1", line_code=3, geo_fips="DE", year=2024)

Command line:
    bea datasets
    bea nipa T10101 --frequency Q --year 2023,2024 --tidy --out gdp.csv
"""

from __future__ import annotations

import collections  # Rolling windows of bytes and errors.
import os  # Reads the BEA_API_KEY environment variable.
import re  # Recognises period labels and quarter codes.
import threading  # Guards the shared byte and error windows.
import time  # The clock of the rolling windows.
from importlib import metadata  # The package version for the CLI.
from itertools import starmap
from pathlib import Path  # Paths of the files written.
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the BEA API.

# Shared plumbing of the wrappers (logging, throttle, retries, CLI, frames).
from wrapkit.cli import literal_keeping_codes, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import empty_tidy, period_start, snake, tidy_frame
from wrapkit.http import (
    QuotaExhausted,
    RateLimit,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import RedactFilter, configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Mapping, Sequence

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import polars as pl
    from wrapkit.io import FrameFormat

__all__ = [
    "BASE_URL",
    "BEA",
    "BEA_LIMIT",
    "DATASETS",
    "MAX_BYTES_PER_MINUTE",
    "MAX_ERRORS_PER_MINUTE",
    "NOTICE",
    "RATE_LIMIT",
    "BEAError",
    "QuotaExhausted",
    "main",
]

# Package name, also the logger name.
_PACKAGE = "pybea"

#: The one endpoint of the BEA Data API.
BASE_URL = "https://apps.bea.gov/api/data"

#: The notice BEA's API terms of service ask every application to display.
NOTICE = (
    "This product uses the Bureau of Economic Analysis (BEA) Data API but is "
    "not endorsed or certified by BEA."
)

# Where the limits below are stated.
_LIMITS_SOURCE = (
    "BEA API For Data Retrieval User Guide (April 20, 2026), pages 4-5, "
    "https://apps.bea.gov/api/_pdf/bea_web_service_api_user_guide.pdf "
    "(read 2026-12-05)"
)

#: The request limit: 100 requests a minute per UserID, enforced as one
#: request every 0.6 s.
BEA_LIMIT = RateLimit(per_minute=100, source=_LIMITS_SOURCE)

#: The same limit under the name the sibling wrappers use.
RATE_LIMIT = BEA_LIMIT

#: Data a UserID may retrieve in any 60 seconds (100 MB, counted in bytes of
#: 10**6 so the client stops a little early).
MAX_BYTES_PER_MINUTE = 100_000_000

#: Errors a UserID may cause in any 60 seconds.
MAX_ERRORS_PER_MINUTE = 30

# The window of the byte and error limits, in seconds.
_WINDOW = 60.0

#: The datasets the API offers (``GetDatasetList`` gives the current list),
#: spelled as the API spells them.
DATASETS = (
    "NIPA",
    "NIUnderlyingDetail",
    "MNE",
    "FixedAssets",
    "ITA",
    "IIP",
    "InputOutput",
    "IntlServTrade",
    "IntlServSTA",
    "GDPbyIndustry",
    "Regional",
    "UnderlyingGDPbyIndustry",
    "APIDatasetMetaData",
)

# Canonical spelling of each dataset, by its lower-case name.
_CANONICAL = {name.lower(): name for name in DATASETS}

# Throttle key: every client in the process shares one budget for this host.
_HOST = "apps.bea.gov"

# Environment variable holding the UserID.
_ENV_KEY = "BEA_API_KEY"

# Where a UserID is requested (by the user, by e-mail).
_SIGNUP_URL = "https://apps.bea.gov/API/signup/"

# The query parameter that carries the key, in the spellings a URL may use.
_KEY_PARAMS = ("UserID", "USERID", "UserId", "userid", "userID")

_USER_AGENT = user_agent(
    "pybea-client", "0.1", "https://github.com/hmorao95/pybea-client"
)

# APIErrorCode of a locked-out user ("Request Denied - exceeded Requests per
# minute quota").
_LOCKOUT_CODE = "7"

# HTTP statuses with a meaning of their own here.
_HTTP_ERROR = 400
_HTTP_TOO_MANY = 429

# Columns of a GetData row that are not dimensions of the tidy shape.
_VALUE = "DataValue"
_UNIT = "CL_UNIT"
_UNIT_MULT = "UNIT_MULT"
_NOTE = "NoteRef"
_PERIOD = "TimePeriod"
_NOT_DIMENSIONS = frozenset(
    {_VALUE, _UNIT, _UNIT_MULT, _NOTE, _PERIOD, "Year", "Quarter"}
)

# The column that names the series in each dataset's rows, in order of
# preference; it becomes the ``variable`` of the tidy shape.
_VARIABLE_COLUMNS = ("SeriesCode", "TimeSeriesId", "Code", "SeriesID", "TableID")

# Dimension names that wrapkit's snake_case would spell badly.
_RENAMES = {"IndustrYDescription": "industry_description"}

# Label columns: compared as values, not used as keys, by the incremental
# helpers (BEA rewords them now and then).
_LABEL = re.compile(r"(description|name)$", re.IGNORECASE)

# The extra columns of the tidy shape, after ``unit``.
_TIDY_EXTRAS = ("unit_mult", "flag", "note_ref")

# Quarter codes of GDPbyIndustry rows (``I`` to ``IV``, or ``1`` to ``4``).
_QUARTERS = {"I": 1, "II": 2, "III": 3, "IV": 4, "1": 1, "2": 2, "3": 3, "4": 4}

# The frequency of a period label: 2024, 2024Q3, 2024M07.
_FREQUENCY_OF = (
    (re.compile(r"^\d{4}$"), "A"),
    (re.compile(r"^\d{4}Q[1-4]$", re.IGNORECASE), "Q"),
    (re.compile(r"^\d{4}M\d{1,2}$", re.IGNORECASE), "M"),
)

_log = package_logger(_PACKAGE)

# Marks the handlers the CLI installs, so a second call replaces them.
_CLI_HANDLER_FLAG = "_pybea_cli_handler"

# The key travels in the query string, and both HTTP clients log full URLs
# (urllib3 at DEBUG). One filter masks ``UserID=<value>`` and every
# registered key on those loggers and on the package logger.
_REDACT_FILTER = RedactFilter(_KEY_PARAMS).install(_PACKAGE)


class BEAError(RuntimeError):
    """
    An error answer from the BEA API.

    Attributes:
        code (str | None): BEA's ``APIErrorCode``, when it sent one.
        status (int | None): The HTTP status of the answer.
    """

    def __init__(
        self, message: str, code: str | None = None, status: int | None = None
    ) -> None:
        """
        Store the message, BEA's error code and the HTTP status.

        Args:
            message (str): The message, with the key already masked.
            code (str | None): BEA's ``APIErrorCode``.
            status (int | None): The HTTP status.
        """
        super().__init__(message)
        self.code = code
        self.status = status


# --------------------------------------------------------------------------- #
# Byte and error limits
# --------------------------------------------------------------------------- #
class _Meter:
    """
    Rolling 60-second counts of the bytes received and the errors caused.

    wrapkit's throttle spaces requests but cannot count bytes or errors, the
    other two limits BEA applies per UserID. One meter per host is shared by
    every client in the process, like the throttle's history.
    """

    def __init__(self) -> None:
        """Start with empty windows."""
        self.lock = threading.Lock()
        self.received: collections.deque[tuple[float, int]] = collections.deque()
        self.errors: collections.deque[float] = collections.deque()

    def _prune(self, now: float) -> None:
        """
        Drop entries older than the window.

        Args:
            now (float): The current monotonic time.
        """
        cutoff = now - _WINDOW
        while self.received and self.received[0][0] <= cutoff:
            self.received.popleft()
        while self.errors and self.errors[0] <= cutoff:
            self.errors.popleft()

    def check(self) -> None:
        """
        Raise when another request could trip BEA's lockout.

        Raises:
            QuotaExhausted: If the last 60 seconds hold
                :data:`MAX_ERRORS_PER_MINUTE` errors or
                :data:`MAX_BYTES_PER_MINUTE` bytes.
        """
        with self.lock:
            now = time.monotonic()
            self._prune(now)
            if len(self.errors) >= MAX_ERRORS_PER_MINUTE:
                free_in = self.errors[0] + _WINDOW - now
                msg = (
                    f"BEA allows {MAX_ERRORS_PER_MINUTE} errors a minute and "
                    f"{len(self.errors)} came in the last 60 s; another request "
                    "could lock the UserID out. Retry in "
                    f"{max(free_in, 0.0):.0f} s. No request was sent."
                )
                raise QuotaExhausted(msg)
            used = sum(size for _, size in self.received)
            if used >= MAX_BYTES_PER_MINUTE:
                free_in = self.received[0][0] + _WINDOW - now
                msg = (
                    "BEA allows 100 MB of data a minute and "
                    f"{used / 1e6:.1f} MB came in the last 60 s; another "
                    "request could lock the UserID out. Retry in "
                    f"{max(free_in, 0.0):.0f} s. No request was sent."
                )
                raise QuotaExhausted(msg)

    def record_bytes(self, size: int) -> None:
        """
        Count the body of one answer.

        Args:
            size (int): Its length in bytes.
        """
        with self.lock:
            self.received.append((time.monotonic(), size))

    def record_error(self) -> None:
        """Count one error answer."""
        with self.lock:
            self.errors.append(time.monotonic())

    def hook(self, response: requests.Response, *_args: Any, **_kwargs: Any) -> None:
        """
        Count an answer as ``requests`` receives it (a response hook).

        Every attempt passes here, retries included: its body counts towards
        the byte limit and an HTTP error status towards the error limit. An
        error reported in the JSON body of an HTTP 200 answer is counted by
        the client once it has read the body.

        Args:
            response (requests.Response): The answer.
            *_args (Any): Ignored hook arguments.
            **_kwargs (Any): Ignored hook arguments.
        """
        self.record_bytes(len(response.content))
        if response.status_code >= _HTTP_ERROR:
            self.record_error()


# One meter per host, shared by every client in the process.
_METERS: dict[str, _Meter] = {}
_METERS_LOCK = threading.Lock()


def _meter(key: str) -> _Meter:
    """
    Return the shared meter of a host, creating it once.

    Args:
        key (str): The host.

    Returns:
        _Meter: The meter every client of that host uses.
    """
    with _METERS_LOCK:
        return _METERS.setdefault(key, _Meter())


class _BEAThrottle(Throttle):
    """A throttle held to :data:`BEA_LIMIT` that also checks the byte and error limits."""

    def __init__(self, requests_per_second: float | None, meter: _Meter) -> None:
        """
        Set the rate and the meter.

        Args:
            requests_per_second (float | None): The caller's rate, at most
                that of :data:`BEA_LIMIT`; ``None`` for the limit's rate.
            meter (_Meter): The byte and error counts checked before each
                request.
        """
        super().__init__(requests_per_second, _log, limit=BEA_LIMIT, key=_HOST)
        self.meter = meter

    def wait(self) -> None:
        """Check the byte and error limits, then wait for the request's turn."""
        self.meter.check()
        super().wait()


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def _dataset(name: str) -> str:
    """
    Spell a dataset name as the API does (``nipa`` becomes ``NIPA``).

    Unknown names are passed through, so datasets BEA adds later still work.

    Args:
        name (str): The dataset name, any case.

    Returns:
        str: The canonical spelling, or ``name`` stripped.

    Raises:
        ValueError: If the name is empty.
    """
    text = str(name).strip()
    if not text:
        msg = "No dataset given; see BEA().datasets() for the list."
        raise ValueError(msg)
    return _CANONICAL.get(text.lower(), text)


def _param_value(value: object) -> str:
    """
    Render one parameter value as BEA expects it.

    Several values (a list, tuple, set or range) are joined with commas, as
    BEA's ``MultipleAcceptedFlag`` parameters take them.

    Args:
        value (object): A string, a number or an iterable of them.

    Returns:
        str: The value as text.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple, set, frozenset, range)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return ",".join(str(v).strip() for v in items)
    return str(value)


def _query(params: Mapping[str, object]) -> list[tuple[str, str]]:
    """
    Turn keyword parameters into query pairs, leaving out the ``None`` ones.

    Args:
        params (Mapping[str, object]): Parameter name to value.

    Returns:
        list[tuple[str, str]]: The (name, value) pairs.

    Raises:
        ValueError: If a parameter tries to set the key, method or format.
    """
    reserved = {"userid", "method", "resultformat", "datasetname"}
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if value is None:
            continue
        if name.lower() in reserved:
            msg = f"{name} is set by the client; do not pass it as a parameter."
            raise ValueError(msg)
        pairs.append((name, _param_value(value)))
    return pairs


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
def _records(value: object) -> list[dict[str, Any]]:
    """
    Return a list of row objects, whether BEA sent a list or a single object.

    Args:
        value (object): A list of dicts, a dict or nothing.

    Returns:
        list[dict[str, Any]]: The rows.
    """
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def _results(payload: object) -> list[dict[str, Any]]:
    """
    Return the ``Results`` objects of an answer.

    ``Results`` is usually one object; GDPbyIndustry sends a list of them.

    Args:
        payload (object): The decoded JSON answer.

    Returns:
        list[dict[str, Any]]: The result objects (empty if there are none).
    """
    root = payload.get("BEAAPI", {}) if isinstance(payload, dict) else {}
    return _records(root.get("Results")) if isinstance(root, dict) else []


def _api_error(payload: object) -> tuple[str | None, str] | None:
    """
    Find a BEA error in an answer.

    BEA puts it under ``BEAAPI.Results.Error`` (sometimes under
    ``BEAAPI.Error``), with ``APIErrorCode``, ``APIErrorDescription`` and at
    times an ``ErrorDetail`` that says more.

    Args:
        payload (object): The decoded JSON answer.

    Returns:
        tuple[str | None, str] | None: The error code and the message, or
        ``None`` when the answer is not an error.
    """
    root = payload.get("BEAAPI", {}) if isinstance(payload, dict) else {}
    if not isinstance(root, dict):
        return None
    errors = _records(root.get("Error"))
    for result in _records(root.get("Results")):
        errors.extend(_records(result.get("Error")))
    if not errors:
        return None
    error = errors[0]
    code = error.get("APIErrorCode")
    text = str(error.get("APIErrorDescription") or "unknown error").strip()
    details = [
        str(d.get("Description")).strip()
        for d in _records(error.get("ErrorDetail"))
        if d.get("Description")
    ]
    if details:
        text = f"{text} {' '.join(details)}"
    return (None if code is None else str(code)), text


def _numbers(values: pd.Series) -> tuple[pd.Series, pd.Series]:
    """
    Parse BEA's value text into numbers, keeping the markers.

    Commas are thousands separators (``"1,234.5"``). Markers such as
    ``(D)`` (suppressed), ``(NA)`` (not available), ``(NM)`` or ``...``
    become NaN, and the marker goes into the flag; a blank value is NaN with
    no flag.

    Args:
        values (pd.Series): The ``DataValue`` column.

    Returns:
        tuple[pd.Series, pd.Series]: The numbers (float64) and the flags
        (string, ``<NA>`` where the value is a number or blank).
    """
    text = values.astype("string").str.strip()
    numbers = pd.to_numeric(text.str.replace(",", "", regex=False), errors="coerce")
    numbers = numbers.astype("float64")
    marker = numbers.isna() & text.notna() & text.ne("")
    flags = text.where(marker.fillna(value=False).astype(bool))
    return numbers, flags


def _period_label(row_year: object, quarter: object) -> str:
    """
    Build a period label from GDPbyIndustry's ``Year`` and ``Quarter``.

    Annual rows repeat the year (or leave the quarter blank); quarterly rows
    carry ``I`` to ``IV`` (or ``1`` to ``4``).

    Args:
        row_year (object): The ``Year`` cell.
        quarter (object): The ``Quarter`` cell.

    Returns:
        str: ``2024`` or ``2024Q3``.
    """
    year = str(row_year).strip()
    number = _QUARTERS.get(str(quarter).strip().upper())
    return f"{year}Q{number}" if number else year


def _labels(frame: pd.DataFrame) -> pd.Series:
    """
    Return the period label of each row.

    Args:
        frame (pd.DataFrame): The raw rows.

    Returns:
        pd.Series: ``TimePeriod``, or a label built from ``Year`` and
        ``Quarter``, or ``Year``; missing when none is there.
    """
    if _PERIOD in frame.columns:
        return frame[_PERIOD].astype("string").str.strip()
    if "Year" in frame.columns and "Quarter" in frame.columns:
        built = list(
            starmap(_period_label, zip(frame["Year"], frame["Quarter"], strict=True))
        )
        return pd.Series(built, index=frame.index, dtype="string")
    if "Year" in frame.columns:
        return frame["Year"].astype("string").str.strip()
    return pd.Series(pd.NA, index=frame.index, dtype="string")


def _start(label: str) -> pd.Timestamp | None:
    """
    Return the start of one period label, or ``None`` when it cannot be read.

    Args:
        label (str): The label.

    Returns:
        pd.Timestamp | None: The first day of the period, or ``None``.
    """
    try:
        return period_start(label)
    except ValueError:
        return None


def _dates(labels: pd.Series) -> pd.Series:
    """
    Parse period labels (``2024``, ``2024Q3``, ``2024M07``) into start dates.

    Args:
        labels (pd.Series): The labels.

    Returns:
        pd.Series: The first day of each period (``datetime64[ns]``), NaT
        where a label cannot be read.
    """
    parsed = {str(label): _start(str(label)) for label in labels.dropna().unique()}
    return pd.to_datetime(labels.map(parsed)).astype("datetime64[ns]")


def _frequency(label: object) -> str | None:
    """
    Tell the frequency of a period label.

    Args:
        label (object): ``2024``, ``2024Q3``, ``2024M07`` or anything else.

    Returns:
        str | None: ``A``, ``Q`` or ``M``, or ``None`` for another label.
    """
    text = str(label).strip()
    for pattern, code in _FREQUENCY_OF:
        if pattern.match(text):
            return code
    return None


def _data_frame(results: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """
    Build the default-shape frame of a GetData answer.

    BEA's columns are kept as they come. A parsed ``date`` goes first,
    ``DataValue`` becomes float64 (markers in a ``flag`` column right after
    it) and ``UNIT_MULT`` an integer. The footnotes go into
    ``frame.attrs["notes"]``, a mapping of ``NoteRef`` to text.

    Args:
        results (Sequence[Mapping[str, Any]]): The ``Results`` objects.

    Returns:
        pd.DataFrame: One row per data cell.
    """
    rows = [row for result in results for row in _records(result.get("Data"))]
    notes = {
        str(note.get(_NOTE, "")).strip(): str(note.get("NoteText", "")).strip()
        for result in results
        for note in _records(result.get("Notes"))
    }
    frame = pd.DataFrame(rows)
    if frame.empty:
        frame = pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]")})
        frame.attrs["notes"] = notes
        return frame
    frame.insert(0, "date", _dates(_labels(frame)))
    if _VALUE in frame.columns:
        numbers, flags = _numbers(frame[_VALUE])
        frame[_VALUE] = numbers
        frame.insert(list(frame.columns).index(_VALUE) + 1, "flag", flags)
    if _UNIT_MULT in frame.columns:
        frame[_UNIT_MULT] = pd.to_numeric(frame[_UNIT_MULT], errors="coerce").astype(
            "Int64"
        )
    frame.attrs["notes"] = notes
    return frame


def _variable_column(frame: pd.DataFrame) -> str | None:
    """
    Pick the column that names the series.

    Args:
        frame (pd.DataFrame): A default-shape frame.

    Returns:
        str | None: ``SeriesCode`` (NIPA), ``TimeSeriesId`` (ITA, IIP,
        services trade), ``Code`` (Regional), ``SeriesID`` (MNE),
        ``TableID`` (GDP by industry), or ``None``.
    """
    return next((c for c in _VARIABLE_COLUMNS if c in frame.columns), None)


def _dimension_map(frame: pd.DataFrame, variable: str | None) -> dict[str, str]:
    """
    Map a default-shape frame's descriptive columns to tidy dimension names.

    Args:
        frame (pd.DataFrame): A default-shape frame.
        variable (str | None): The column that becomes ``variable``.

    Returns:
        dict[str, str]: Raw column name to snake_case dimension name.
    """
    skip = {*_NOT_DIMENSIONS, "date", "flag", variable}
    return {
        col: _RENAMES.get(col, snake(col))
        for col in map(str, frame.columns)
        if col not in skip
    }


def _to_tidy(frame: pd.DataFrame, dataset: str) -> pd.DataFrame:
    """
    Reshape a default-shape frame into the shared tidy shape.

    The descriptive columns become snake_case dimensions; a ``frequency``
    dimension is added from the period label when BEA sends none (NIPA mixes
    annual, quarterly and monthly rows of one series). The series code goes
    into ``variable``, the number into ``value``, ``CL_UNIT`` into ``unit``.
    After ``unit`` come ``unit_mult`` (BEA's ``UNIT_MULT``, not applied),
    ``flag`` and ``note_ref``.

    Args:
        frame (pd.DataFrame): The default-shape frame.
        dataset (str): The dataset, the ``variable`` when no column names the
            series.

    Returns:
        pd.DataFrame: Columns ``date``, the dimensions, ``variable``,
        ``value``, ``unit``, ``unit_mult``, ``flag`` and ``note_ref``, sorted
        by the dimensions, then ``date``.
    """
    variable = _variable_column(frame)
    dims = _dimension_map(frame, variable)
    part = frame[list(dims)].rename(columns=dims)
    if "frequency" not in part.columns:
        part["frequency"] = _labels(frame).map(_frequency)
    dim_cols = [*part.columns, "variable"]
    if frame.empty or _VALUE not in frame.columns:
        empty = empty_tidy(dim_cols)
        for col in _TIDY_EXTRAS:
            empty[col] = pd.Series(dtype="Int64" if col == "unit_mult" else "string")
        return empty
    part.insert(0, "date", frame["date"])
    part["variable"] = frame[variable] if variable else dataset
    part["value"] = frame[_VALUE]
    part["unit"] = frame[_UNIT] if _UNIT in frame.columns else None
    extras = {
        "unit_mult": frame[_UNIT_MULT] if _UNIT_MULT in frame.columns else None,
        "flag": frame["flag"],
        "note_ref": frame[_NOTE] if _NOTE in frame.columns else None,
    }
    for col, values in extras.items():
        part[col] = values
    for col in dim_cols:
        part[col] = part[col].astype("string")
    # Sort first, the way tidy_frame does (stable, dimensions then date), so
    # its own sort keeps this order and the extra columns stay aligned.
    part = part.sort_values([*dim_cols, "date"], kind="stable").reset_index(drop=True)
    tidy = tidy_frame(part, dim_cols)
    tidy["unit_mult"] = pd.to_numeric(part["unit_mult"], errors="coerce").astype(
        "Int64"
    )
    tidy["flag"] = part["flag"].astype("string")
    tidy["note_ref"] = part["note_ref"].astype("string")
    tidy.attrs["notes"] = frame.attrs.get("notes", {})
    return tidy


def _finish(
    frame: pd.DataFrame, dataset: str, *, tidy: bool, as_polars: bool
) -> pd.DataFrame | pl.DataFrame:
    """
    Apply the opt-in output options to a default-shape result.

    Args:
        frame (pd.DataFrame): The default-shape result.
        dataset (str): The dataset name.
        tidy (bool): Reshape into the tidy long shape.
        as_polars (bool): Return a polars DataFrame instead of pandas.

    Returns:
        pd.DataFrame | pl.DataFrame: The result in the requested shape.
    """
    if tidy:
        frame = _to_tidy(frame, dataset)
    return _to_polars(frame, "pybea-client") if as_polars else frame


def _redacted(exc: requests.RequestException) -> requests.RequestException:
    """
    Copy a ``requests`` error with the key masked in its message.

    Its message quotes the request URL, whose query string carries the key.
    Raise the copy ``from None`` so the original stays out of tracebacks.

    Args:
        exc (requests.RequestException): The error.

    Returns:
        requests.RequestException: An error of the same type (or a plain
        ``RequestException``) with the key masked.
    """
    text = _REDACT_FILTER.redact(str(exc))
    try:
        return type(exc)(text)
    except TypeError:  # pragma: no cover - every requests error takes a message
        return requests.RequestException(text)


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class BEA:
    """
    Client for the BEA Data API.

    One instance lists the datasets, their parameters and the values those
    take, fetches data into pandas (or polars) DataFrames, writes them to
    files and keeps a long CSV current. Every request waits on one throttle
    held to :data:`BEA_LIMIT`, shared by every client in the process, and on
    the byte and error limits (:data:`MAX_BYTES_PER_MINUTE`,
    :data:`MAX_ERRORS_PER_MINUTE`). Transient failures (429, 5xx, dropped
    connections) are retried; a numeric ``Retry-After`` is waited out.

    This product uses the Bureau of Economic Analysis (BEA) Data API but is
    not endorsed or certified by BEA.

    Args:
        api_key (str | None): The 36-character BEA UserID. When omitted the
            ``BEA_API_KEY`` environment variable is used; without either,
            calls that hit the network raise :class:`ValueError`. Register
            for a free key at https://apps.bea.gov/API/signup/.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): The rate of requests, at most
            that of :data:`BEA_LIMIT` (100 a minute); ``None`` (the default)
            for the limit's rate. A faster rate raises
            :class:`wrapkit.http.RateLimitError`.
        session (requests.Session | None): A pre-configured session, used as
            passed; a new one with the package's User-Agent when ``None``.
    """

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 120.0,
        requests_per_second: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        """
        Set up the client; no request is made.

        Args:
            api_key (str | None): UserID, or ``None`` to read ``BEA_API_KEY``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Request rate, at most that of
                :data:`BEA_LIMIT`; ``None`` for the limit's rate.
            session (requests.Session | None): Optional pre-built session.
        """
        self._api_key = api_key or os.environ.get(_ENV_KEY) or None
        _REDACT_FILTER.register(self._api_key)
        # BEA echoes the key upper-cased in the Request block of its answers.
        _REDACT_FILTER.register(self._api_key.upper() if self._api_key else None)
        self.timeout = timeout
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._meter = _meter(_HOST)
        self._throttle = _BEAThrottle(requests_per_second, self._meter)
        # In-memory memo of metadata answers for the life of this client.
        # Nothing is written to disk.
        self._memo: dict[tuple[str, ...], pd.DataFrame] = {}

    def __repr__(self) -> str:
        """
        Describe the client without the key.

        Returns:
            str: ``BEA(key=set)`` or ``BEA(key=missing)``.
        """
        state = "set" if self._api_key else "missing"
        return f"BEA(key={state}, timeout={self.timeout})"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _params(
        self, method: str, extra: Iterable[tuple[str, str]] = ()
    ) -> list[tuple[str, str]]:
        """
        Build a request's parameters, the key first.

        Args:
            method (str): The API method.
            extra (Iterable[tuple[str, str]]): Further (name, value) pairs.

        Returns:
            list[tuple[str, str]]: The parameters.

        Raises:
            ValueError: If no key is configured.
        """
        if not self._api_key:
            msg = (
                "No BEA API key configured. Pass api_key=... or set the "
                f"{_ENV_KEY} environment variable. Register for a free key at "
                f"{_SIGNUP_URL}."
            )
            raise ValueError(msg)
        return [
            ("UserID", self._api_key),
            ("method", method),
            ("ResultFormat", "JSON"),
            *extra,
        ]

    def _request(
        self, method: str, extra: Sequence[tuple[str, str]] = ()
    ) -> list[dict[str, Any]]:
        """
        Make one request and return its ``Results`` objects.

        The single choke point: it adds the key, waits on the throttle and
        the byte and error limits, retries transient failures, counts error
        answers and turns BEA's error objects into :class:`BEAError`. The
        echoed ``Request`` (which repeats the key) is dropped.

        Args:
            method (str): The API method.
            extra (Sequence[tuple[str, str]]): The method's parameters.

        Returns:
            list[dict[str, Any]]: The ``Results`` objects.

        Raises:
            BEAError: If BEA answers with an error, or with something that is
                not JSON.
        """
        params = self._params(method, extra)
        _log.debug("GET %s %s", BASE_URL, loggable(params, _KEY_PARAMS))
        try:
            resp = get_with_retries(
                self.session,
                BASE_URL,
                throttle=self._throttle,
                logger=_log,
                label=f"BEA {method}",  # never the URL: it holds the key
                params=params,
                timeout=self.timeout,
                hooks={"response": [self._meter.hook]},
            )
        except requests.RequestException as exc:
            error = _redacted(exc)
            raise error from None
        status = resp.status_code
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        found = _api_error(payload)
        if found is not None:
            code, text = found
            if status < _HTTP_ERROR:
                self._meter.record_error()  # the hook counted only HTTP errors
            msg = f"BEA API error {code} (HTTP {status}): {text}"
            if code == _LOCKOUT_CODE or status == _HTTP_TOO_MANY:
                wait = resp.headers.get("Retry-After")
                msg += (
                    f" BEA locks the UserID out for a while (Retry-After: {wait} s)."
                    if wait
                    else " BEA locks the UserID out for a while."
                )
            raise BEAError(_REDACT_FILTER.redact(msg), code, status)
        if status >= _HTTP_ERROR:
            try:
                resp.raise_for_status()
            except requests.RequestException as exc:
                error = _redacted(exc)
                raise error from None
        if payload is None:
            snippet = _REDACT_FILTER.redact(resp.text.strip()[:120])
            msg = (
                f"BEA answered something that is not JSON (HTTP {status}): {snippet!r}"
            )
            raise BEAError(msg, None, status)
        return _results(payload)

    def _metadata(
        self,
        key: tuple[str, ...],
        method: str,
        extra: Sequence[tuple[str, str]],
        field: str,
    ) -> pd.DataFrame:
        """
        Fetch one metadata list, once per client.

        Args:
            key (tuple[str, ...]): The memo key.
            method (str): The API method.
            extra (Sequence[tuple[str, str]]): Its parameters.
            field (str): The ``Results`` field holding the list.

        Returns:
            pd.DataFrame: One row per item (a copy of the memo).
        """
        if key not in self._memo:
            results = self._request(method, extra)
            rows = [row for result in results for row in _records(result.get(field))]
            self._memo[key] = pd.DataFrame(rows)
        return self._memo[key].copy()

    # ------------------------------------------------------------------ #
    # Metadata
    # ------------------------------------------------------------------ #
    def datasets(self) -> pd.DataFrame:
        """
        List the datasets the API offers (``GetDatasetList``).

        Returns:
            pd.DataFrame: Columns ``DatasetName`` and ``DatasetDescription``.
        """
        return self._metadata(("datasets",), "GetDatasetList", [], "Dataset")

    def parameters(self, dataset: str) -> pd.DataFrame:
        """
        List a dataset's parameters (``GetParameterList``).

        Args:
            dataset (str): The dataset, e.g. ``"NIPA"`` (any case).

        Returns:
            pd.DataFrame: One row per parameter: ``ParameterName``,
            ``ParameterDataType``, ``ParameterDescription``,
            ``ParameterIsRequiredFlag``, ``ParameterDefaultValue``,
            ``MultipleAcceptedFlag``, ``AllValue`` (as BEA sends them).
        """
        name = _dataset(dataset)
        return self._metadata(
            ("parameters", name.lower()),
            "GetParameterList",
            [("DatasetName", name)],
            "Parameter",
        )

    def parameter_values(self, dataset: str, parameter: str) -> pd.DataFrame:
        """
        List the values a parameter takes (``GetParameterValues``).

        Args:
            dataset (str): The dataset.
            parameter (str): The parameter, e.g. ``"TableName"``.

        Returns:
            pd.DataFrame: One row per value; the columns depend on the
            dataset (``Key`` and ``Desc``, or ``TableName`` and
            ``Description`` for NIPA, ...).
        """
        name = _dataset(dataset)
        return self._metadata(
            ("values", name.lower(), parameter.lower()),
            "GetParameterValues",
            [("DatasetName", name), ("ParameterName", parameter)],
            "ParamValue",
        )

    def parameter_values_filtered(
        self, dataset: str, target_parameter: str, **filters: object
    ) -> pd.DataFrame:
        """
        List a parameter's values given other parameters (``GetParameterValuesFiltered``).

        Not every dataset supports it; BEA answers error 34 for those, raised
        as :class:`BEAError`.

        Args:
            dataset (str): The dataset.
            target_parameter (str): The parameter whose values are wanted,
                e.g. ``"LineCode"``.
            **filters (object): The other parameters, e.g.
                ``TableName="SAINC1"``.

        Returns:
            pd.DataFrame: Columns ``Key`` and ``Desc``.
        """
        name = _dataset(dataset)
        pairs = _query(filters)
        key = ("filtered", name.lower(), target_parameter.lower(), *map(str, pairs))
        return self._metadata(
            key,
            "GetParameterValuesFiltered",
            [("DatasetName", name), ("TargetParameter", target_parameter), *pairs],
            "ParamValue",
        )

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    @overload
    def get_data(
        self,
        dataset: str,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
        **params: object,
    ) -> pd.DataFrame: ...

    @overload
    def get_data(
        self,
        dataset: str,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
        **params: object,
    ) -> pl.DataFrame: ...

    def get_data(
        self,
        dataset: str,
        *,
        tidy: bool = False,
        as_polars: bool = False,
        **params: object,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch data from any dataset (``GetData``).

        Parameters go by BEA's names (see :meth:`parameters`); several values
        may be a list (joined with commas). Avoid ``ALL`` or ``X`` on more
        than one parameter: BEA asks users not to overuse them.

        Args:
            dataset (str): The dataset, e.g. ``"NIUnderlyingDetail"``.
            tidy (bool): Return the tidy long shape (``date``, dimensions,
                ``variable``, ``value``, ``unit``, ``unit_mult``, ``flag``,
                ``note_ref``).
            as_polars (bool): Return a polars DataFrame.
            **params (object): The dataset's parameters, e.g.
                ``TableName="U20305", Frequency="Q", Year=2024``. ``None``
                values are left out.

        Returns:
            pd.DataFrame | pl.DataFrame: The default shape keeps BEA's
            columns, with ``date`` first, ``DataValue`` as float64 and a
            ``flag`` column after it; ``frame.attrs["notes"]`` maps each
            ``NoteRef`` to its text (pandas only).
        """
        return self._get(dataset, tidy=tidy, as_polars=as_polars, **params)

    def _get(
        self, dataset: str, *, tidy: bool, as_polars: bool, **params: object
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch data; the untyped-overload body of :meth:`get_data`.

        Args:
            dataset (str): The dataset.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.
            **params (object): The dataset's parameters.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        name = _dataset(dataset)
        results = self._request("GetData", [("DatasetName", name), *_query(params)])
        frame = _data_frame(results)
        _log.info("%s: %d rows", name, len(frame))
        return _finish(frame, name, tidy=tidy, as_polars=as_polars)

    @overload
    def nipa(
        self,
        table_name: str,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def nipa(
        self,
        table_name: str,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def nipa(
        self,
        table_name: str,
        frequency: object = "A",
        year: object = "ALL",
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch a National Income and Product Accounts table (dataset ``NIPA``).

        Args:
            table_name (str): The table, e.g. ``"T10101"`` (see
                ``parameter_values("NIPA", "TableName")``).
            frequency (object): ``A``, ``Q``, ``M`` or several (``"A,Q"`` or
                a list).
            year (object): A year, several, or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "NIPA",
            tidy=tidy,
            as_polars=as_polars,
            TableName=table_name,
            Frequency=frequency,
            Year=year,
        )

    @overload
    def gdp_by_industry(
        self,
        table_id: object,
        frequency: object = ...,
        year: object = ...,
        industry: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def gdp_by_industry(
        self,
        table_id: object,
        frequency: object = ...,
        year: object = ...,
        industry: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def gdp_by_industry(
        self,
        table_id: object,
        frequency: object = "A",
        year: object = "ALL",
        industry: object = "ALL",
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch GDP by industry tables (dataset ``GDPbyIndustry``).

        Args:
            table_id (object): One table id (e.g. ``1``, value added by
                industry), several, or ``ALL``.
            frequency (object): ``A``, ``Q`` or both.
            year (object): A year, several, or ``ALL``.
            industry (object): An industry code (e.g. ``"11"``), several, or
                ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`; the period
            comes from ``Year`` and ``Quarter``.
        """
        return self._get(
            "GDPbyIndustry",
            tidy=tidy,
            as_polars=as_polars,
            TableID=table_id,
            Frequency=frequency,
            Year=year,
            Industry=industry,
        )

    @overload
    def ita(
        self,
        indicator: object = ...,
        area_or_country: object = ...,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def ita(
        self,
        indicator: object = ...,
        area_or_country: object = ...,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def ita(
        self,
        indicator: object = None,
        area_or_country: object = None,
        frequency: object = None,
        year: object = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch International Transactions Accounts data (dataset ``ITA``).

        Give one indicator with any areas, or one area with any indicators.
        ``None`` leaves a parameter to BEA's default (``AllCountries`` for
        the area, ``ALL`` for the others).

        Args:
            indicator (object): E.g. ``"BalGds"``, or several.
            area_or_country (object): E.g. ``"China"``, ``"AllCountries"``.
            frequency (object): ``A``, ``QSA``, ``QNSA`` or several.
            year (object): A year, several, or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "ITA",
            tidy=tidy,
            as_polars=as_polars,
            Indicator=indicator,
            AreaOrCountry=area_or_country,
            Frequency=frequency,
            Year=year,
        )

    @overload
    def iip(
        self,
        type_of_investment: object = ...,
        component: object = ...,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def iip(
        self,
        type_of_investment: object = ...,
        component: object = ...,
        frequency: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def iip(
        self,
        type_of_investment: object = None,
        component: object = None,
        frequency: object = None,
        year: object = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch International Investment Position data (dataset ``IIP``).

        Give one type of investment with any years, or one year with any
        types. ``None`` leaves a parameter to BEA's default (``ALL``).

        Args:
            type_of_investment (object): E.g. ``"FinAssetsExclFinDeriv"``.
            component (object): E.g. ``"Pos"`` (the position) or
                ``"ChgPosPrice"``.
            frequency (object): ``A``, ``QNSA`` or both.
            year (object): A year, several, or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "IIP",
            tidy=tidy,
            as_polars=as_polars,
            TypeOfInvestment=type_of_investment,
            Component=component,
            Frequency=frequency,
            Year=year,
        )

    @overload
    def intl_serv_trade(
        self,
        type_of_service: object = ...,
        trade_direction: object = ...,
        affiliation: object = ...,
        area_or_country: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def intl_serv_trade(
        self,
        type_of_service: object = ...,
        trade_direction: object = ...,
        affiliation: object = ...,
        area_or_country: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def intl_serv_trade(
        self,
        type_of_service: object = None,
        trade_direction: object = None,
        affiliation: object = None,
        area_or_country: object = None,
        year: object = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch international trade in services (dataset ``IntlServTrade``).

        Give one type of service with any areas, or one area with any types.
        ``None`` leaves a parameter to BEA's default.

        Args:
            type_of_service (object): E.g. ``"AllServiceTypes"``,
                ``"Telecom"``.
            trade_direction (object): ``Exports``, ``Imports``, ``Balance``
                or ``SupplementalIns``.
            affiliation (object): E.g. ``"AllAffiliations"``,
                ``"Unaffiliated"``.
            area_or_country (object): E.g. ``"Germany"``, ``"AllCountries"``.
            year (object): A year, several, or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "IntlServTrade",
            tidy=tidy,
            as_polars=as_polars,
            TypeOfService=type_of_service,
            TradeDirection=trade_direction,
            Affiliation=affiliation,
            AreaOrCountry=area_or_country,
            Year=year,
        )

    @overload
    def intl_serv_sta(
        self,
        channel: object = ...,
        destination: object = ...,
        industry: object = ...,
        area_or_country: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def intl_serv_sta(
        self,
        channel: object = ...,
        destination: object = ...,
        industry: object = ...,
        area_or_country: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def intl_serv_sta(
        self,
        channel: object = None,
        destination: object = None,
        industry: object = None,
        area_or_country: object = None,
        year: object = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch services supplied through affiliates (dataset ``IntlServSTA``).

        ``None`` leaves a parameter to BEA's default.

        Args:
            channel (object): E.g. ``"Mofas"``, ``"Mousas"``.
            destination (object): E.g. ``"AllForeign"``, ``"AllUs"``.
            industry (object): E.g. ``"RetailTrade"``, ``"AllInd"``.
            area_or_country (object): E.g. ``"India"``, ``"AllCountries"``.
            year (object): A year, several, or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "IntlServSTA",
            tidy=tidy,
            as_polars=as_polars,
            Channel=channel,
            Destination=destination,
            Industry=industry,
            AreaOrCountry=area_or_country,
            Year=year,
        )

    @overload
    def regional(
        self,
        table_name: str,
        line_code: object,
        geo_fips: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def regional(
        self,
        table_name: str,
        line_code: object,
        geo_fips: object = ...,
        year: object = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def regional(
        self,
        table_name: str,
        line_code: object,
        geo_fips: object = "STATE",
        year: object = "LAST5",
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch a regional accounts statistic (dataset ``Regional``).

        Args:
            table_name (str): The table, e.g. ``"CAINC1"`` or ``"SAGDP2"``.
            line_code (object): The line (statistic) in the table, e.g. ``3``;
                ``ALL`` needs a single area in ``geo_fips``.
            geo_fips (object): ``STATE``, ``COUNTY``, ``MSA``, a state's postal
                code (its counties), or 5-digit FIPS codes (keep them as text:
                ``"01000"``).
            year (object): Years, ``LAST5``, ``LAST10`` or ``ALL``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.
        """
        return self._get(
            "Regional",
            tidy=tidy,
            as_polars=as_polars,
            TableName=table_name,
            LineCode=line_code,
            GeoFips=geo_fips,
            Year=year,
        )

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self, path: str | Path, fmt: FrameFormat, dataset: str, params: dict[str, Any]
    ) -> Path:
        """
        Fetch data and write it in one format.

        Args:
            path (str | Path): The destination.
            fmt (FrameFormat): ``csv``, ``excel``, ``parquet`` or ``json``.
            dataset (str): The dataset.
            params (dict[str, Any]): Forwarded to :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        params.pop("as_polars", None)
        frame = self.get_data(dataset, **params)
        out = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), out)
        return out

    def to_csv(self, path: str | Path, dataset: str, **params: Any) -> Path:
        """
        Fetch data and write a CSV file.

        Args:
            path (str | Path): The destination.
            dataset (str): The dataset.
            **params (Any): Forwarded to :meth:`get_data` (``tidy`` and the
                dataset's parameters).

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", dataset, params)

    def to_excel(self, path: str | Path, dataset: str, **params: Any) -> Path:
        """
        Fetch data and write an Excel (.xlsx) workbook.

        Args:
            path (str | Path): The destination.
            dataset (str): The dataset.
            **params (Any): Forwarded to :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", dataset, params)

    def to_parquet(self, path: str | Path, dataset: str, **params: Any) -> Path:
        """
        Fetch data and write a Parquet file.

        Args:
            path (str | Path): The destination.
            dataset (str): The dataset.
            **params (Any): Forwarded to :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", dataset, params)

    def to_json(self, path: str | Path, dataset: str, **params: Any) -> Path:
        """
        Fetch data and write a JSON file (one record per row).

        Args:
            path (str | Path): The destination.
            dataset (str): The dataset.
            **params (Any): Forwarded to :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", dataset, params)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    @staticmethod
    def _row_key(frame: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
        """
        Return a frame's key columns and the columns compared for revisions.

        In the default shape the key is every BEA column but the value, the
        unit, the multiplier, the note references and the labels (the
        ``date`` is derived from the period columns, which are in the key).
        In the tidy shape it is the dimensions, ``variable`` and ``date``.
        Labels (columns ending in ``Description`` or ``Name``) are compared,
        not keyed: BEA rewords them now and then.

        Args:
            frame (pd.DataFrame): A fetched frame.
            tidy (bool): Whether it is in the tidy shape.

        Returns:
            tuple[list[str], list[str]]: The key columns and the compared
            columns.
        """
        if tidy:
            values = ["value", "flag"]
            skip = {"value", "unit", *_TIDY_EXTRAS}
        else:
            values = [_VALUE, "flag"]
            skip = {"date", _VALUE, "flag", _UNIT, _UNIT_MULT, _NOTE}
        candidates = [c for c in map(str, frame.columns) if c not in skip]
        labels = [c for c in candidates if _LABEL.search(c)]
        keys = [c for c in candidates if c not in labels]
        return keys, [*values, *labels]

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        dataset: str,
        *,
        include_revisions: bool = True,
        **params: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the rows missing from an earlier extract.

        Args:
            existing (pd.DataFrame | str | Path): The earlier extract, as a
                DataFrame or a CSV path, in the same shape.
            dataset (str): The dataset.
            include_revisions (bool): Also return rows whose value BEA has
                revised since.
            **params (Any): Forwarded to :meth:`get_data` (``tidy`` and the
                dataset's parameters).

        Returns:
            pd.DataFrame: The new (and revised) rows; empty when up to date.
        """
        params.pop("as_polars", None)
        tidy = bool(params.get("tidy"))
        fresh: pd.DataFrame = self.get_data(dataset, **params)
        keys, compared = self._row_key(fresh, tidy=tidy)
        number = "value" if tidy else _VALUE
        stored = read_existing(existing, fresh, [number], text_cols=keys)
        new = select_new(
            fresh, stored, keys, compared, include_revisions=include_revisions
        )
        _log.info("%s: %d new or revised rows", _dataset(dataset), len(new))
        return new

    def update_csv(self, path: str | Path, dataset: str, **params: Any) -> pd.DataFrame:
        """
        Create or update a long CSV with the new and revised rows.

        The first run writes the whole extract. Later runs upsert on the row
        key (see :meth:`new_observations`): new rows are added, revised
        values overwritten, and stored rows the fetch no longer covers kept.
        BEA publishes on a schedule (https://www.bea.gov/news/schedule) and
        asks users not to automate pulls of data that have not changed: run
        this after a release, not on a timer.

        Args:
            path (str | Path): The CSV to create or update.
            dataset (str): The dataset.
            **params (Any): Forwarded to :meth:`get_data`; use the same
                ``tidy`` setting on every run.

        Returns:
            pd.DataFrame: The rows added or revised (empty when up to date).
        """
        path = Path(path)
        params.pop("as_polars", None)
        tidy = bool(params.get("tidy"))
        fresh: pd.DataFrame = self.get_data(dataset, **params)
        if not path.exists() or path.stat().st_size == 0:
            if fresh.empty:
                _log.info("No data fetched; %s not written", path)
                return fresh
            fresh.to_csv(path, index=False)
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        keys, compared = self._row_key(fresh, tidy=tidy)
        number = "value" if tidy else _VALUE
        stored = read_existing(path, fresh, [number], text_cols=keys)
        changed = select_new(fresh, stored, keys, compared)
        if changed.empty:
            _log.info("%s is already up to date", path)
            return changed
        order = [*(c for c in keys if c != "date"), "date"] if tidy else keys
        combined = upsert(stored, fresh, keys, order)
        combined.to_csv(path, index=False)
        _log.info(
            "Upserted %d new or revised rows into %s (%d rows)",
            len(changed),
            path,
            len(combined),
        )
        return changed


# ---------------------------------------------------------------------- #
# CLI
# ---------------------------------------------------------------------- #
def _version() -> str:
    """
    Return the installed package version.

    Returns:
        str: The version, or ``unknown`` when the package is not installed.
    """
    try:
        return metadata.version("pybea-client")
    except metadata.PackageNotFoundError:  # pragma: no cover - run from a checkout
        return "unknown"


def _emit(frame: pd.DataFrame, out: str | None) -> str:
    """
    Print a frame, or write it to ``out`` (format by extension).

    Args:
        frame (pd.DataFrame): The data.
        out (str | None): The destination; a bare name goes to ``outputs/``.

    Returns:
        str: The table as text, or a line naming the file written.
    """
    if out is None:
        return frame.to_string(index=False)
    path = write_frame(frame, resolve_out(out))
    return f"Wrote {len(frame):,} rows to {path}"


class _Cli:
    """
    Command line for the BEA Data API (pybea-client).

    This product uses the Bureau of Economic Analysis (BEA) Data API but is
    not endorsed or certified by BEA.

    Needs a free BEA UserID in the BEA_API_KEY environment variable
    (https://apps.bea.gov/API/signup/). Every command that prints a table takes
    ``--out FILE`` to write it instead (.csv, .xlsx, .parquet or .json; a bare
    name goes to outputs/). ``--log-level`` and ``--log-file`` work with any
    command.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a client.

        Tests replace the ``_bea`` attribute with a network-free client.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default) or ``ERROR``; lines go to stderr.
            log_file (str | None): Append a full DEBUG log to this file; a
                bare name goes to ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._bea = BEA()

    @staticmethod
    def version() -> str:
        """
        Print the version and BEA's notice.

        Returns:
            str: The version line and the notice.
        """
        return f"pybea-client {_version()}\n{NOTICE}"

    def datasets(self, out: str | None = None) -> str:
        """
        List the datasets.

        Args:
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table, or a status line.
        """
        return _emit(self._bea.datasets(), out)

    def parameters(self, dataset: str, out: str | None = None) -> str:
        """
        List a dataset's parameters.

        Args:
            dataset (str): The dataset, e.g. NIPA.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table, or a status line.
        """
        return _emit(self._bea.parameters(dataset), out)

    def parameter_values(
        self, dataset: str, parameter: str, out: str | None = None
    ) -> str:
        """
        List the values of a parameter.

        Args:
            dataset (str): The dataset.
            parameter (str): The parameter, e.g. TableName.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table, or a status line.
        """
        return _emit(self._bea.parameter_values(dataset, parameter), out)

    def parameter_values_filtered(
        self,
        dataset: str,
        target_parameter: str,
        filters: dict[str, object] | None = None,
        out: str | None = None,
    ) -> str:
        """
        List a parameter's values given others.

        Args:
            dataset (str): The dataset, e.g. Regional.
            target_parameter (str): The parameter, e.g. LineCode.
            filters (dict[str, object] | None): The other parameters, e.g.
                ``'{TableName: SAINC1}'``.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.parameter_values_filtered(
            dataset, target_parameter, **(filters or {})
        )
        return _emit(frame, out)

    def get_data(
        self,
        dataset: str,
        params: dict[str, object] | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch data from any dataset.

        Args:
            dataset (str): The dataset, e.g. NIUnderlyingDetail.
            params (dict[str, object] | None): Its parameters, e.g.
                ``'{TableName: U20305, Frequency: Q, Year: 2024}'``.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        chosen: dict[str, Any] = dict(params or {})
        frame = self._bea.get_data(dataset, tidy=tidy, **chosen)
        return _emit(frame, out)

    def nipa(
        self,
        table_name: str,
        frequency: object = "A",
        year: object = "ALL",
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch a NIPA table.

        Args:
            table_name (str): The table, e.g. T10101.
            frequency (object): A, Q, M or several (A,Q).
            year (object): Years (2023,2024) or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.nipa(table_name, frequency, year, tidy=tidy)
        return _emit(frame, out)

    def gdp_by_industry(
        self,
        table_id: object,
        frequency: object = "A",
        year: object = "ALL",
        industry: object = "ALL",
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch GDP by industry tables.

        Args:
            table_id (object): Table id(s) or ALL.
            frequency (object): A, Q or A,Q.
            year (object): Years or ALL.
            industry (object): Industry code(s) or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.gdp_by_industry(
            table_id, frequency, year, industry, tidy=tidy
        )
        return _emit(frame, out)

    def ita(
        self,
        indicator: object = None,
        area_or_country: object = None,
        frequency: object = None,
        year: object = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch international transactions.

        Args:
            indicator (object): E.g. BalGds.
            area_or_country (object): E.g. China.
            frequency (object): A, QSA or QNSA.
            year (object): Years or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.ita(indicator, area_or_country, frequency, year, tidy=tidy)
        return _emit(frame, out)

    def iip(
        self,
        type_of_investment: object = None,
        component: object = None,
        frequency: object = None,
        year: object = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch the international investment position.

        Args:
            type_of_investment (object): E.g. FinAssetsExclFinDeriv.
            component (object): E.g. Pos.
            frequency (object): A or QNSA.
            year (object): Years or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.iip(type_of_investment, component, frequency, year, tidy=tidy)
        return _emit(frame, out)

    def intl_serv_trade(
        self,
        type_of_service: object = None,
        trade_direction: object = None,
        affiliation: object = None,
        area_or_country: object = None,
        year: object = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch international trade in services.

        Args:
            type_of_service (object): E.g. AllServiceTypes.
            trade_direction (object): Exports, Imports, Balance.
            affiliation (object): E.g. AllAffiliations.
            area_or_country (object): E.g. Germany.
            year (object): Years or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.intl_serv_trade(
            type_of_service,
            trade_direction,
            affiliation,
            area_or_country,
            year,
            tidy=tidy,
        )
        return _emit(frame, out)

    def intl_serv_sta(
        self,
        channel: object = None,
        destination: object = None,
        industry: object = None,
        area_or_country: object = None,
        year: object = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch services supplied through affiliates.

        Args:
            channel (object): E.g. Mofas.
            destination (object): E.g. AllForeign.
            industry (object): E.g. RetailTrade.
            area_or_country (object): E.g. India.
            year (object): Years or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.intl_serv_sta(
            channel, destination, industry, area_or_country, year, tidy=tidy
        )
        return _emit(frame, out)

    def regional(
        self,
        table_name: str,
        line_code: object,
        geo_fips: object = "STATE",
        year: object = "LAST5",
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch a regional statistic.

        Args:
            table_name (str): The table, e.g. CAINC1.
            line_code (object): The line, e.g. 3.
            geo_fips (object): STATE, COUNTY, MSA, a state code or FIPS codes.
            year (object): Years, LAST5, LAST10 or ALL.
            out (str | None): Write to this file instead of printing.
            tidy (bool): Use the tidy long shape.

        Returns:
            str: The table, or a status line.
        """
        frame = self._bea.regional(table_name, line_code, geo_fips, year, tidy=tidy)
        return _emit(frame, out)

    def update_csv(
        self,
        path: str,
        dataset: str,
        params: dict[str, object] | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Create or update a long CSV with new and revised rows.

        Args:
            path (str): The CSV; a bare name goes to outputs/.
            dataset (str): The dataset.
            params (dict[str, object] | None): Its parameters.
            tidy (bool): Keep the file in the tidy long shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        target = resolve_out(path)
        changed = self._bea.update_csv(target, dataset, tidy=tidy, **(params or {}))
        return f"Wrote {len(changed):,} new/revised rows -> {target}"


#: CLI parameters parsed so codes keep their leading zeros (GeoFips "01000").
_CODE_PARSERS = {
    "params": literal_keeping_codes,
    "filters": literal_keeping_codes,
    "geo_fips": literal_keeping_codes,
    "line_code": literal_keeping_codes,
    "table_id": literal_keeping_codes,
    "industry": literal_keeping_codes,
}

#: Every boolean CLI flag, pinned to ``True`` when given bare.
_BOOL_FLAGS = ("tidy",)


def _keep_codes_as_text() -> None:
    """Make the CLI keep leading zeros of codes (calling it again is harmless)."""
    set_parse_fns(_Cli, _CODE_PARSERS)


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (missing key, BEA error, limit reached, HTTP failure)
    prints a concise ``Error: ...`` on stderr, with the key masked, and exits
    with code 1; the traceback goes to the log.
    """
    _keep_codes_as_text()
    run(
        _Cli,
        name="bea",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
