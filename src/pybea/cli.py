"""
This module provides the command-line interface: the ``bea`` console script and ``python -m pybea``.

A small :class:`_Cli` facade over :class:`~pybea.client.BEA` that
`python-fire <https://github.com/google/python-fire>`_ turns into subcommands.
:func:`cli` is the console-script entry point: it sets UTF-8 on redirected
output and runs :func:`main`.

Command line:
    bea datasets
    bea nipa T10101 --frequency Q --year 2023,2024 --tidy --out gdp.csv
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For rewrapping redirected output as UTF-8
import sys  # For the standard streams
from importlib import metadata  # For the package version the CLI shows
from typing import TYPE_CHECKING, Any  # For type hints

import requests  # For catching request errors to report them cleanly

# Shared plumbing of the wrappers (logging, throttle, retries, CLI, frames).
from wrapkit.cli import (
    literal_keeping_codes,  # For parsing arguments while keeping leading zeros
    resolve_out,  # For routing bare output filenames into outputs/
    run,  # For running Fire with clean error reporting
    set_parse_fns,  # For attaching the parsers to the commands
)
from wrapkit.io import write_frame  # For writing a result to a file
from wrapkit.log import configure_logging  # For the CLI's console and log-file handlers

from pybea.client import BEA, NOTICE, _log  # For the client, its notice and its logger

if TYPE_CHECKING:
    # polars is an optional extra, imported lazily at runtime (as_polars).
    import pandas as pd  # For the DataFrame type


# Marks the handlers the CLI installs, so a second call replaces them.
_CLI_HANDLER_FLAG = "_pybea_cli_handler"


# ---------------------------------------------------------------------- #
# CLI
# ---------------------------------------------------------------------- #
def _version() -> str:
    """
    This function returns the installed package version.

    Returns:
        str: The version, or ``unknown`` when the package is not installed.
    """
    try:
        return metadata.version("pybea-client")
    except metadata.PackageNotFoundError:  # pragma: no cover - run from a checkout
        return "unknown"


def _emit(frame: pd.DataFrame, out: str | None) -> str:
    """
    This function prints a frame, or writes it to ``out`` (format by extension).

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
    This class is the command line for the BEA Data API (pybea-client).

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
        This method sets up CLI logging and a client.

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
        This method prints the version and BEA's notice.

        Returns:
            str: The version line and the notice.
        """
        return f"pybea-client {_version()}\n{NOTICE}"

    def datasets(self, out: str | None = None) -> str:
        """
        This method lists the datasets.

        Args:
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table, or a status line.
        """
        return _emit(self._bea.datasets(), out)

    def parameters(self, dataset: str, out: str | None = None) -> str:
        """
        This method lists a dataset's parameters.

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
        This method lists the values of a parameter.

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
        This method lists a parameter's values given others.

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
        This method fetches data from any dataset.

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
        This method fetches a NIPA table.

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
        This method fetches GDP by industry tables.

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
        This method fetches international transactions.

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
        This method fetches the international investment position.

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
        This method fetches international trade in services.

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
        This method fetches services supplied through affiliates.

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
        This method fetches a regional statistic.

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
        This method creates or updates a long CSV with new and revised rows.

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
    """This function makes the CLI keep leading zeros of codes (calling it again is harmless)."""
    set_parse_fns(_Cli, _CODE_PARSERS)


def main() -> None:
    """
    This function runs the Fire-generated command-line interface.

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


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes
    through to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``bea`` console script (and ``python -m pybea``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
