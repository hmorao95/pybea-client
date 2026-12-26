"""
This module provides the client for the U.S. Bureau of Economic Analysis (BEA) Data API.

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
:class:`~pybea.exceptions.BEAError`. Values arrive as text formatted with
commas, and suppressed or missing cells carry markers such as ``(D)`` or
``(NA)``: they become NaN, with the marker kept in a ``flag`` column. The
regional tables send such a cell as ``0`` with the marker in ``NoteRef``; it is
read the same way.

BEA limits each UserID to 100 requests, 100 MB of data and 30 errors a minute,
and locks a user who exceeds any of them out for a minute. :class:`BEA` spaces
requests to the request limit and counts bytes and errors over a rolling 60
seconds, raising :class:`~wrapkit.http.QuotaExhausted` before a request that
could trip the lockout. Nothing is stored on disk: every call goes to the API.
This is the only module of the package that makes HTTP requests.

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
"""

from __future__ import annotations  # For postponed evaluation of annotations

import collections  # For the rolling windows of bytes and errors
import json  # For the way an answer writes a line break inside a key
import os  # For the BEA_API_KEY environment variable
import threading  # For guarding the shared byte and error windows
import time  # For the clock of the rolling windows
from pathlib import Path  # For the output file paths
from typing import TYPE_CHECKING, Any, Literal, overload, override  # For type hints

import pandas as pd  # For the DataFrames the client returns
import requests  # For the session, its responses and HTTP errors

# Shared plumbing of the wrappers (client base class, logging, throttle,
# retries, CLI, frames).
from wrapkit.client import BaseClient  # For the shared client base
from wrapkit.frames import snake  # For the tidy names of BEA's columns
from wrapkit.http import (
    QuotaExhausted,  # For the error raised when a budget is spent
    RateLimit,  # For the request limit
    Throttle,  # For the throttle the byte and error budgets extend
    user_agent,  # For the package User-Agent
)
from wrapkit.incremental import (
    key_strings,  # For comparing rows by their key
    read_existing,  # For reading an earlier extract
    select_new,  # For picking new and revised rows
    update_frame,  # For the shared CSV update
    upsert,  # For sorting a repaired file as the update does
)
from wrapkit.io import (
    frame_format,  # For refusing a file that is not a CSV
    write_frame,  # For the CSV/Excel/Parquet/JSON writers
)
from wrapkit.log import package_logger  # For the package logger

from pybea.exceptions import BEAError  # For the API error type
from pybea.frames import (
    _LABEL,  # For the label column
    _LAYOUT,  # For the display-order columns
    _LINE,  # For the line-number column
    _NOTE,  # For the note column
    _SELECTION,  # For the selection columns of MNE rows
    _TIDY_EXTRAS,  # For the extra tidy columns
    _UNFORMATTED,  # For the repeated value column
    _UNIT,  # For the unit column
    _UNIT_MULT,  # For the unit multiplier column
    _VALUE,  # For the value column
    _add_selection,  # For naming the selection in MNE rows
    _data_frame,  # For the default data frame
    _finish,  # For the opt-in output options
    _withheld,  # For the withheld cells of a stored file
)
from pybea.parsing import _api_error, _records, _results  # For reading the API answers
from pybea.query import _dataset, _query  # For dataset names and query parameters

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Sequence  # For argument types

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import polars as pl  # For the polars return type
    from wrapkit.io import FrameFormat  # For the output format type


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


_log = package_logger(_PACKAGE)


# --------------------------------------------------------------------------- #
# Byte and error limits
# --------------------------------------------------------------------------- #
class _Meter:
    """
    This class keeps rolling 60-second counts of the bytes received and the errors caused.

    wrapkit's throttle spaces requests but cannot count bytes or errors, the
    other two limits BEA applies per UserID. One meter per host is shared by
    every client in the process, like the throttle's history.
    """

    def __init__(self) -> None:
        """This method starts with empty windows."""
        self.lock = threading.Lock()
        self.received: collections.deque[tuple[float, int]] = collections.deque()
        self.errors: collections.deque[float] = collections.deque()

    def _prune(self, now: float) -> None:
        """
        This method drops entries older than the window.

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
        This method raises when another request could trip BEA's lockout.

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
        This method counts the body of one answer.

        Args:
            size (int): Its length in bytes.
        """
        with self.lock:
            self.received.append((time.monotonic(), size))

    def record_error(self) -> None:
        """This method counts one error answer."""
        with self.lock:
            self.errors.append(time.monotonic())

    def count(self, response: requests.Response) -> None:
        """
        This method counts an answer as it arrives.

        Every attempt passes here, retries included: its body counts towards
        the byte limit and an HTTP error status towards the error limit. An
        error reported in the JSON body of an HTTP 200 answer is counted by
        the client once it has read the body.

        Args:
            response (requests.Response): The answer.
        """
        self.record_bytes(len(response.content))
        if response.status_code >= _HTTP_ERROR:
            self.record_error()


# One meter per host, shared by every client in the process.
_METERS: dict[str, _Meter] = {}
_METERS_LOCK = threading.Lock()


def _meter(key: str) -> _Meter:
    """
    This function returns the shared meter of a host, creating it once.

    Args:
        key (str): The host.

    Returns:
        _Meter: The meter every client of that host uses.
    """
    with _METERS_LOCK:
        return _METERS.setdefault(key, _Meter())


class _BEAThrottle(Throttle):
    """This class is a throttle held to :data:`BEA_LIMIT` that also checks the byte and error limits."""

    def __init__(self, requests_per_second: float | None, meter: _Meter) -> None:
        """
        This method sets the rate and the meter.

        Args:
            requests_per_second (float | None): The caller's rate, at most
                that of :data:`BEA_LIMIT`; ``None`` for the limit's rate.
            meter (_Meter): The byte and error counts checked before each
                request.
        """
        super().__init__(requests_per_second, _log, limit=BEA_LIMIT, key=_HOST)
        self.meter = meter

    def wait(self) -> None:
        """This method checks the byte and error limits, then waits for the request's turn."""
        self.meter.check()
        super().wait()


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class BEA(BaseClient):
    """
    This class is a client for the BEA Data API.

    One instance lists the datasets, their parameters and the values those
    take, fetches data into pandas (or polars) DataFrames, writes them to
    files and keeps a long CSV current. Every request waits on one throttle
    held to :data:`BEA_LIMIT`, shared by every client in the process, and on
    the byte and error limits (:data:`MAX_BYTES_PER_MINUTE`,
    :data:`MAX_ERRORS_PER_MINUTE`). Transient failures (429, 5xx, dropped
    connections) are retried; a numeric ``Retry-After`` is waited out. The
    session, the timeout, the retries and the masking of the key come from
    :class:`wrapkit.client.BaseClient`.

    This product uses the Bureau of Economic Analysis (BEA) Data API but is
    not endorsed or certified by BEA.

    Args:
        api_key (str | None): The 36-character BEA UserID. When omitted the
            ``BEA_API_KEY`` environment variable is used; without either,
            calls that hit the network raise :class:`ValueError`. A client
            that replays a wrapkit snapshot needs none. Register for a free
            key at https://apps.bea.gov/API/signup/.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): The rate of requests, at most
            that of :data:`BEA_LIMIT` (100 a minute); ``None`` (the default)
            for the limit's rate. A faster rate raises
            :class:`wrapkit.http.RateLimitError`.
        session (requests.Session | None): A pre-configured session, used as
            passed; a new one with the package's User-Agent when ``None``.
    """

    distribution = "pybea-client"
    project_url = "https://github.com/hmorao95/pybea-client"
    default_base_url = BASE_URL
    default_timeout = 120.0
    # The throttle is a _BEAThrottle held to these, built in __init__ and
    # passed to BaseClient (it also checks the byte and error limits).
    rate_limit = BEA_LIMIT
    throttle_key = _HOST
    logger = _log
    error_class = BEAError
    key_env = _ENV_KEY
    # The key travels in the query string: masked there in log lines, in
    # error messages and in the URLs urllib3 logs.
    key_params = _KEY_PARAMS
    # Answers are decoded with the encoding requests picks, not a forced one;
    # _check sets Windows-1252 on an answer that is not UTF-8.
    response_encoding = None
    # A caller's session keeps a User-Agent of its own (requests' default one
    # is replaced by the client's).
    force_user_agent = False

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 120.0,
        requests_per_second: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method sets up the client; no request is made.

        Args:
            api_key (str | None): UserID, or ``None`` to read ``BEA_API_KEY``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Request rate, at most that of
                :data:`BEA_LIMIT`; ``None`` for the limit's rate.
            session (requests.Session | None): Optional pre-built session.
        """
        self._meter = _meter(_HOST)
        super().__init__(
            api_key=api_key,
            timeout=timeout,
            session=session,
            throttle=_BEAThrottle(requests_per_second, self._meter),
        )
        # BEA echoes the key upper-cased in the Request block of its answers,
        # and JSON writes a line break or a tab inside a key as an escape.
        if self._api_key:
            for spelling in (self._api_key, self._api_key.upper()):
                self._register_secret(spelling)
                self._register_secret(json.dumps(spelling)[1:-1])
        if session is None:
            self.session.headers["User-Agent"] = self.user_agent
        # In-memory memo of metadata answers for the life of this client.
        # Nothing is written to disk.
        self._memo: dict[tuple[str, ...], pd.DataFrame] = {}

    def __repr__(self) -> str:
        """
        This method describes the client without the key.

        Returns:
            str: ``BEA(key=set)`` or ``BEA(key=missing)``.
        """
        state = "set" if self._api_key else "missing"
        return f"BEA(key={state}, timeout={self.timeout})"

    # ------------------------------------------------------------------ #
    # BaseClient hooks
    # ------------------------------------------------------------------ #
    @override
    def _resolve_key(self, api_key: str | None) -> str | None:
        """
        This method returns the UserID: ``api_key``, else ``BEA_API_KEY``, else ``None``.

        Blanks and line breaks around the key are removed: a key read from a
        file often ends with one. An empty or blank ``api_key`` reads the
        environment too.

        Args:
            api_key (str | None): The ``api_key`` given to the constructor.

        Returns:
            str | None: The UserID, or ``None`` when there is none.
        """
        given = (api_key or "").strip()
        return given or os.environ.get(_ENV_KEY, "").strip() or None

    @override
    def _user_agent(self) -> str:
        """
        This method returns the User-Agent a session the client creates sends.

        Returns:
            str: wrapkit's browser-like User-Agent naming ``pybea-client``.
        """
        return _USER_AGENT

    @override
    def _on_answer(self, resp: requests.Response, attempt: int) -> None:
        """
        This method counts every answer towards the byte and error limits, retries included.

        Args:
            resp (requests.Response): The answer.
            attempt (int): The attempt that got it.
        """
        del attempt
        self._meter.count(resp)

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns BEA's error objects, HTTP errors and non-JSON answers into errors.

        An error object in an HTTP 200 answer is counted towards the error
        limit here (:meth:`_on_answer` counts only HTTP errors). An answer
        that is not valid UTF-8 is read as Windows-1252: BEA's own client
        reports such answers, and accented letters would otherwise be lost.

        Args:
            resp (requests.Response): The final answer.
            label (str): ``BEA <method>``.

        Raises:
            BEAError: If BEA answers with an error object, or with something
                that is not JSON.
            requests.HTTPError: For an HTTP error without a BEA error object,
                with the key masked.
        """
        del label
        status = resp.status_code
        try:
            resp.content.decode("utf-8")
        except UnicodeDecodeError:
            resp.encoding = "cp1252"
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        found = _api_error(payload)
        if found is not None:
            code, text = found
            if status < _HTTP_ERROR:
                self._meter.record_error()  # _on_answer counted only HTTP errors
            msg = f"BEA API error {code} (HTTP {status}): {text}"
            if code == _LOCKOUT_CODE or status == _HTTP_TOO_MANY:
                wait = resp.headers.get("Retry-After")
                msg += (
                    f" BEA locks the UserID out for a while (Retry-After: {wait} s)."
                    if wait
                    else " BEA locks the UserID out for a while."
                )
            raise BEAError(self._mask(msg), code, status)
        if status >= _HTTP_ERROR:
            reason = None
            try:
                resp.raise_for_status()
            except requests.HTTPError as exc:
                reason = self._mask(str(exc))
            # The original quotes the URL, key included. Raised outside the
            # except block, the new error does not carry it as __context__.
            if reason is not None:
                raise requests.HTTPError(reason)
        if payload is None:
            # Masked before it is cut: the start of a key cut in two would show.
            snippet = self._mask(resp.text).strip()[:120]
            msg = (
                f"BEA answered something that is not JSON (HTTP {status}): {snippet!r}"
            )
            raise BEAError(msg, None, status)

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _params(
        self, method: str, extra: Iterable[tuple[str, str]] = ()
    ) -> list[tuple[str, str]]:
        """
        This method builds a request's parameters, the key first.

        Args:
            method (str): The API method.
            extra (Iterable[tuple[str, str]]): Further (name, value) pairs.

        Returns:
            list[tuple[str, str]]: The parameters.

        Raises:
            ValueError: If no key is configured, unless a snapshot is replayed
                (which sends nothing).
        """
        if self._api_key is None and not self._replaying:
            msg = (
                "No BEA API key configured. Pass api_key=... or set the "
                f"{_ENV_KEY} environment variable. Register for a free key at "
                f"{_SIGNUP_URL}."
            )
            raise ValueError(msg)
        return [
            ("UserID", self._require_key()),
            ("method", method),
            ("ResultFormat", "JSON"),
            *extra,
        ]

    def _request(
        self, method: str, extra: Sequence[tuple[str, str]] = ()
    ) -> list[dict[str, Any]]:
        """
        This method makes one request and returns its ``Results`` objects.

        The single choke point: it adds the key and sends the request through
        BaseClient's ``_send``, which waits on the throttle and the byte and
        error limits, retries transient failures, counts every answer
        (:meth:`_on_answer`) and turns BEA's error objects into
        :class:`BEAError` (:meth:`_check`). The echoed ``Request`` (which
        repeats the key) is dropped.

        Args:
            method (str): The API method.
            extra (Sequence[tuple[str, str]]): The method's parameters.

        Returns:
            list[dict[str, Any]]: The ``Results`` objects.

        Raises:
            BEAError: If BEA answers with an error, or with something that is
                not JSON.
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _check
        resp = self._send(
            "GET",
            BASE_URL,
            params=self._params(method, extra),
            label=f"BEA {method}",  # never the URL: it holds the key
            log_label=BASE_URL,  # the request line masks the key
        )
        return _results(resp.json())

    def _metadata(
        self,
        key: tuple[str, ...],
        method: str,
        extra: Sequence[tuple[str, str]],
        field: str,
    ) -> pd.DataFrame:
        """
        This method fetches one metadata list, once per client.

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
        This method lists the datasets the API offers (``GetDatasetList``).

        Returns:
            pd.DataFrame: Columns ``DatasetName`` and ``DatasetDescription``.
        """
        return self._metadata(("datasets",), "GetDatasetList", [], "Dataset")

    def parameters(self, dataset: str) -> pd.DataFrame:
        """
        This method lists a dataset's parameters (``GetParameterList``).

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
        This method lists the values a parameter takes (``GetParameterValues``).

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
        This method lists a parameter's values given other parameters (``GetParameterValuesFiltered``).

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
        This method fetches data from any dataset (``GetData``).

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

        Raises:
            BEAError: If BEA answers with an error, or without a ``Data``
                list (as it does for ``APIDatasetMetaData``).
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _get
        return self._get(dataset, tidy=tidy, as_polars=as_polars, **params)

    def _get(
        self, dataset: str, *, tidy: bool, as_polars: bool, **params: object
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches data; the untyped-overload body of :meth:`get_data`.

        Args:
            dataset (str): The dataset.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame.
            **params (object): The dataset's parameters.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`get_data`.

        Raises:
            BEAError: If the answer has no ``Data`` list.
        """
        name = _dataset(dataset)
        pairs = _query(params)
        results = self._request("GetData", [("DatasetName", name), *pairs])
        if not any("Data" in result for result in results):
            msg = (
                f"BEA answered the {name} request without a Data list and "
                "without an error message, so there are no rows to return. "
                "Check the parameters; the answer of APIDatasetMetaData always "
                "has another form, which pybea does not read."
            )
            raise BEAError(msg)
        frame = _data_frame(results)
        if name == "MNE":
            _add_selection(frame, pairs)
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
        This method fetches a National Income and Product Accounts table (dataset ``NIPA``).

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
        This method fetches GDP by industry tables (dataset ``GDPbyIndustry``).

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
        This method fetches International Transactions Accounts data (dataset ``ITA``).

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
        This method fetches International Investment Position data (dataset ``IIP``).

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
        This method fetches international trade in services (dataset ``IntlServTrade``).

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
        This method fetches services supplied through affiliates (dataset ``IntlServSTA``).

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
        This method fetches a regional accounts statistic (dataset ``Regional``).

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
        This method fetches data and writes it in one format.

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
        This method fetches data and writes a CSV file.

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
        This method fetches data and writes an Excel (.xlsx) workbook.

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
        This method fetches data and writes a Parquet file.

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
        This method fetches data and writes a JSON file (one record per row).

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
        This method returns a frame's key columns and the columns compared for revisions.

        In the default shape the key is every BEA column but the value, the
        unit, the multiplier, the note references and the labels (the
        ``date`` is derived from the period columns, which are in the key).
        In the tidy shape it is the dimensions, ``variable`` and ``date``.
        Labels (columns ending in ``Description`` or ``Name``, but not the
        table code in ``TableName``) are compared, not keyed: BEA rewords
        them now and then. So is MNE's
        ``DataValueUnformatted``, which repeats the value. MNE's display
        orders are neither, since they only place a cell in BEA's table; they
        join the key when the fetched rows cannot be told apart without them.

        Args:
            frame (pd.DataFrame): A fetched frame.
            tidy (bool): Whether it is in the tidy shape.

        Returns:
            tuple[list[str], list[str]]: The key columns and the compared
            columns.
        """
        columns = list(map(str, frame.columns))
        unformatted, *layout = (
            snake(c) if tidy else c for c in (_UNFORMATTED, *_LAYOUT)
        )
        if tidy:
            values = ["value", "flag"]
            skip = {"value", "unit", *_TIDY_EXTRAS}
        else:
            values = [_VALUE, "flag"]
            skip = {"date", _VALUE, "flag", _UNIT, _UNIT_MULT, _NOTE}
        if unformatted in columns:
            values.append(unformatted)
        skip |= {unformatted, *layout}
        candidates = [c for c in columns if c not in skip]
        labels = [c for c in candidates if _LABEL.search(c)]
        keys = [c for c in candidates if c not in labels]
        layout = [c for c in layout if c in columns]
        if layout and frame.duplicated(keys).any():
            keys += layout
        return keys, [*values, *labels]

    def _read_stored(
        self, existing: pd.DataFrame | str | Path, fresh: pd.DataFrame, *, tidy: bool
    ) -> tuple[pd.DataFrame, pd.DataFrame, list[str], list[str]]:
        """
        This method reads an earlier extract and says how to compare it with the fetched rows.

        An MNE extract of pybea-client 0.3.0 or earlier lacks the columns that
        name its selection. The fetched rows then go without them, so the
        extract keeps its columns, and a warning says so.

        Args:
            existing (pd.DataFrame | str | Path): The extract, or its CSV; a
                missing file gives no rows.
            fresh (pd.DataFrame): The fetched rows.
            tidy (bool): Whether they are in the tidy shape.

        Returns:
            tuple[pd.DataFrame, pd.DataFrame, list[str], list[str]]: The
            stored rows, the fetched rows, the key columns and the compared
            columns.
        """
        number = "value" if tidy else _VALUE
        keys, compared = self._row_key(fresh, tidy=tidy)
        stored = read_existing(existing, fresh, [number], text_cols=keys)
        selection = {*_SELECTION, *map(snake, _SELECTION)}
        unnamed = [c for c in keys if c in selection and c not in stored.columns]
        if unnamed and number in stored.columns:
            _log.warning(
                "The stored MNE extract does not say which direction, "
                "classification, ownership level and affiliates it holds "
                "(pybea-client 0.3.0 and earlier did not store them). The "
                "fetched rows replace stored ones with the same codes: use the "
                "extract for one selection only, or delete it and fetch it again."
            )
            fresh = fresh.drop(columns=unnamed)
            keys, compared = self._row_key(fresh, tidy=tidy)
        return stored, fresh, keys, compared

    @staticmethod
    def _restore_names(
        stored: pd.DataFrame, fresh: pd.DataFrame, keys: list[str]
    ) -> pd.DataFrame:
        """
        This method puts back the accented letters that an earlier version misread in key columns.

        pybea-client 0.3.0 and earlier read a Windows-1252 answer as UTF-8.
        Some keys hold names (MNE's ``Row`` and ``Column``), which would no
        longer match the fetched ones.

        Args:
            stored (pd.DataFrame): The stored rows.
            fresh (pd.DataFrame): The fetched rows.
            keys (list[str]): The key columns.

        Returns:
            pd.DataFrame: ``stored`` itself when no such name is found, else
            a corrected copy.
        """
        for col in set(keys) - {"date"}:
            names = fresh[col].dropna().astype(str).unique()
            misread = {
                name.encode("cp1252", "replace").decode("utf-8", "replace"): name
                for name in names
                if not name.isascii()
            }
            if stored[col].isin(list(misread)).any():
                stored = stored.assign(**{col: stored[col].replace(misread)})
        return stored

    @staticmethod
    def _follow_lines(
        stored: pd.DataFrame,
        fresh: pd.DataFrame,
        keys: list[str],
        path: Path | None = None,
    ) -> pd.DataFrame:
        """
        This method gives stored rows the line their series has in the fetched table.

        BEA renumbers the lines of a table when it adds one, and the line is
        part of the row key, since a series can stand on two lines. A request
        always brings a whole table, so where it holds a stored series and
        period on other lines only, the series has moved: its stored lines
        that are gone take the fetched ones that are new, in order, and a
        stored line left over is dropped: the fetch gives that series and
        period on the lines the table has now. Rows of periods or series the
        fetch does not hold are kept as they are.

        Args:
            stored (pd.DataFrame): The stored rows.
            fresh (pd.DataFrame): The fetched rows.
            keys (list[str]): The key columns.
            path (Path | None): The stored CSV, for the warning about dropped
                rows; ``None`` when no file is changed.

        Returns:
            pd.DataFrame: ``stored`` itself when no line moved, else a
            renumbered copy.
        """
        line = next((c for c in keys if c in {_LINE, snake(_LINE)}), None)
        if line is None:
            return stored
        others = [c for c in keys if c != line]

        def in_order(rows: pd.DataFrame) -> pd.DataFrame:
            numbers = pd.to_numeric(rows[line], errors="coerce")
            rows = rows.loc[numbers.sort_values(kind="stable").index]
            return rows.assign(place=rows.groupby(others).cumcount())

        have, got = key_strings(stored, keys), key_strings(fresh, keys)
        rows, fetched = map(pd.MultiIndex.from_frame, (have, got))
        moved = ~rows.isin(fetched) & pd.MultiIndex.from_frame(have[others]).isin(
            pd.MultiIndex.from_frame(got[others])
        )
        if not moved.any():
            return stored
        places = in_order(got[~fetched.isin(rows)]).rename(columns={line: "to"})
        left = in_order(have[moved]).reset_index(names="row")
        lines = left.merge(places, on=[*others, "place"], how="left").set_index("row")
        gone = lines.index[lines["to"].isna()]
        lines = lines.drop(index=gone)
        _log.info("%d stored rows moved to another line of their table", len(lines))
        if path is not None and len(gone):
            _log.warning(
                "%s: removing %d stored row(s) on a line that their table no "
                "longer has; the fetched rows give the same series and periods "
                "on its present lines. First ones (%s): %s",
                path,
                len(gone),
                ", ".join(keys),
                "; ".join(have.loc[gone[:5]].agg(", ".join, axis=1)),
            )
        stored = stored.drop(index=gone)
        stored.loc[lines.index, line] = lines["to"]
        return stored

    @staticmethod
    def _mark_withheld(
        path: Path,
        stored: pd.DataFrame,
        fresh: pd.DataFrame,
        keys: list[str],
        number: str,
    ) -> pd.DataFrame:
        """
        This method blanks the stored zeros of cells that BEA withholds.

        pybea-client 0.3.0 and earlier stored a cell whose marker stands in
        the note reference as 0, with no flag. The rows the fetch covers are
        left to the update, which reports them as revised.

        Args:
            path (Path): The stored CSV, for the log.
            stored (pd.DataFrame): Its rows.
            fresh (pd.DataFrame): The fetched rows, with the same columns.
            keys (list[str]): The key columns.
            number (str): The value column, parsed as a number.

        Returns:
            pd.DataFrame: ``stored`` itself when it holds no such cell, else
            a corrected copy.
        """
        note = _NOTE if number == _VALUE else snake(_NOTE)
        if not {number, note, "flag"} <= set(stored.columns):
            return stored
        have = pd.MultiIndex.from_frame(key_strings(stored, keys))
        fetched = pd.MultiIndex.from_frame(key_strings(fresh, keys))
        markers = _withheld(stored[number], stored["flag"], stored[note]).mask(
            have.isin(fetched)
        )
        hidden = markers.notna()
        if not hidden.any():
            return stored
        _log.warning(
            "%s held %d value(s) that BEA withholds, outside this request, as 0 "
            "or without a flag (pybea-client 0.3.0 and earlier): they are now "
            "missing, with BEA's marker in the flag column",
            path,
            int(hidden.sum()),
        )
        return stored.assign(
            **{
                number: stored[number].mask(hidden),
                "flag": stored["flag"].astype("string").fillna(markers),
            }
        )

    @classmethod
    def _repair(
        cls,
        path: Path,
        stored: pd.DataFrame,
        fresh: pd.DataFrame,
        keys: list[str],
        order: list[str],
        number: str,
    ) -> None:
        """
        This method prepares a stored file for its update.

        It follows the series BEA moved to another line and corrects what an
        earlier version stored wrongly. The file is written once, and only if
        something changed.

        Args:
            path (Path): The stored CSV; it may not exist yet.
            stored (pd.DataFrame): Its rows.
            fresh (pd.DataFrame): The fetched rows.
            keys (list[str]): The key columns.
            order (list[str]): The sort columns.
            number (str): The value column, parsed as a number.
        """
        repaired = stored
        if _NOTE in fresh.columns and _NOTE not in stored.columns:
            # 0.3.0 and earlier left the column out when no row had a note.
            repaired = stored.assign(**{_NOTE: None})
        if set(repaired.columns) != set(fresh.columns):
            return  # another shape: the update raises SchemaChangeError
        repaired = cls._restore_names(repaired, fresh, keys)
        repaired = cls._follow_lines(repaired, fresh, keys, path)
        repaired = cls._drop_repeats(path, repaired, fresh, keys)
        repaired = cls._mark_withheld(path, repaired, fresh, keys, number)
        if repaired is not stored:
            repaired = upsert(repaired, repaired.iloc[:0], keys, order)  # sorted
            write_frame(repaired, path, "csv")

    @staticmethod
    def _drop_repeats(
        path: Path, stored: pd.DataFrame, fresh: pd.DataFrame, keys: list[str]
    ) -> pd.DataFrame:
        """
        This method leaves one stored row for each key an MNE file holds more than once.

        pybea-client 0.2.0 and earlier stored a revised MNE value as a second
        row. Nothing in the file says which row is the newer, so a repeated
        key is only settled when the fetch covers it: one row stays, and the
        update that follows gives it the fetched value.

        Args:
            path (Path): The stored CSV, for the messages.
            stored (pd.DataFrame): Its rows.
            fresh (pd.DataFrame): The fetched rows, with the same columns.
            keys (list[str]): The key columns.

        Returns:
            pd.DataFrame: ``stored`` itself when no key repeats, else the
            rows without the repeats.

        Raises:
            ValueError: If the fetch does not cover a repeated key.
        """
        if not {_UNFORMATTED, snake(_UNFORMATTED)} & set(fresh.columns):
            return stored  # not MNE
        have = pd.MultiIndex.from_frame(key_strings(stored, keys))
        repeated = have.duplicated(keep=False)
        if not repeated.any():
            return stored
        fetched = pd.MultiIndex.from_frame(key_strings(fresh, keys))
        left = have[repeated & ~have.isin(fetched)].unique()
        if len(left):
            msg = (
                f"{path} holds several values for {len(left)} row key(s) that "
                f"this request does not cover (first: "
                f"{dict(zip(keys, left[0], strict=True))}). pybea-client 0.2.0 "
                "and earlier stored a revised MNE value as a second row, and "
                "the file does not say which is current. Nothing was written: "
                "request every year and series the file holds, or delete it "
                "and run update_csv again."
            )
            raise ValueError(msg)
        extra = have.duplicated()
        _log.info("Removing %d repeated rows from %s", int(extra.sum()), path)
        return stored[~extra].reset_index(drop=True)

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        dataset: str,
        *,
        include_revisions: bool = True,
        **params: Any,
    ) -> pd.DataFrame:
        """
        This method fetches only the rows missing from an earlier extract.

        Nothing is written. :meth:`update_csv` returns the same rows; what it
        corrects or removes among the stored rows is in its log only.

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
        stored, fresh, keys, compared = self._read_stored(existing, fresh, tidy=tidy)
        if not stored.empty:
            stored = self._restore_names(stored.reset_index(drop=True), fresh, keys)
            stored = self._follow_lines(stored, fresh, keys)
        repeat = snake(_UNFORMATTED) if tidy else _UNFORMATTED
        if repeat in stored.columns and pd.api.types.is_numeric_dtype(stored[repeat]):
            # A caller's frame read with pandas holds numbers, not BEA's text.
            fresh[repeat] = pd.to_numeric(fresh[repeat], errors="coerce")
        new = select_new(
            fresh, stored, keys, compared, include_revisions=include_revisions
        )
        _log.info("%s: %d new or revised rows", _dataset(dataset), len(new))
        return new

    def update_csv(self, path: str | Path, dataset: str, **params: Any) -> pd.DataFrame:
        """
        This method creates or updates a long CSV with the new and revised rows.

        The first run writes the whole extract. Later runs upsert on the row
        key (see :meth:`new_observations`): new rows are added, revised
        values overwritten, and stored rows the fetch no longer covers kept.
        One file can hold several tables, areas or MNE selections.
        A series that BEA moved to another line of its table keeps one row
        for each period and takes the new line number; a stored line that the
        table no longer has is removed there, with a warning in the log. Zeros
        that pybea-client 0.3.0 and earlier stored for cells BEA withholds
        become missing in the whole file, also with a warning.
        The update is wrapkit's ``update_frame``: rows are sorted by the key
        (``date`` last in the tidy shape), the file has the same bytes on
        every run, and a stored file with other columns (the other shape)
        raises ``wrapkit.incremental.SchemaChangeError``. A file in which
        pybea-client 0.2.0 or earlier stored revised MNE values as second rows
        is cleaned up where the fetch covers those rows.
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

        Raises:
            ValueError: If ``path`` is not a CSV, or if the file holds several
                values for a row that the fetch does not cover.
        """
        path = Path(path)
        if frame_format(path) != "csv":
            msg = f"update_csv updates CSV files, got {path}."
            raise ValueError(msg)
        params.pop("as_polars", None)
        tidy = bool(params.get("tidy"))
        fresh: pd.DataFrame = self.get_data(dataset, **params)
        if fresh.empty:
            # Nothing to add; an empty answer may lack the columns, so it is
            # not handed to the update's column check.
            if not path.exists() or path.stat().st_size == 0:
                _log.info("No data fetched; %s not written", path)
            else:
                _log.info("%s is already up to date", path)
            return fresh
        stored, fresh, keys, compared = self._read_stored(path, fresh, tidy=tidy)
        number = "value" if tidy else _VALUE
        order = [*(c for c in keys if c != "date"), "date"] if tidy else keys
        self._repair(path, stored, fresh, keys, order, number)
        result = update_frame(
            path,
            fresh,
            keys,
            order,
            value_cols=compared,
            number_cols=[number],
            text_cols=keys,
        )
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d new or revised rows into %s (%d rows)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes
