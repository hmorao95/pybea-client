"""
Public package interface for :mod:`pybea`.

This package wraps the U.S. Bureau of Economic Analysis (BEA) Data API: the
dataset list, each dataset's parameters and their values, and the data of any
dataset as pandas or polars DataFrames, with helpers for NIPA, GDP by
industry, the regional accounts, international transactions, the
international investment position and trade in services. The implementation
lives in :mod:`pybea.client` (the client), :mod:`pybea.exceptions`,
:mod:`pybea.query` (dataset names and parameters), :mod:`pybea.parsing` (BEA's
answers), :mod:`pybea.frames` (DataFrames) and :mod:`pybea.cli` (the
command line); the names most callers need are re-exported here, so
``from pybea import BEA`` is enough.

This product uses the Bureau of Economic Analysis (BEA) Data API but is not
endorsed or certified by BEA.

Exports:
    BEA: The client.
    BEAError: An error answer from the BEA API.
    QuotaExhausted: A per-minute byte or error limit is reached; nothing was
        sent (from wrapkit).
    BASE_URL: The API endpoint.
    BEA_LIMIT: The request limit the client enforces (100 a minute).
    RATE_LIMIT: The same limit, under the sibling wrappers' name.
    MAX_BYTES_PER_MINUTE: The data limit per minute (100 MB).
    MAX_ERRORS_PER_MINUTE: The error limit per minute (30).
    DATASETS: The datasets the API offers.
    NOTICE: The notice BEA's terms ask applications to display.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations

from pybea.cli import main
from pybea.client import (
    BASE_URL,
    BEA,
    BEA_LIMIT,
    MAX_BYTES_PER_MINUTE,
    MAX_ERRORS_PER_MINUTE,
    NOTICE,
    RATE_LIMIT,
)
from pybea.exceptions import BEAError, QuotaExhausted
from pybea.query import DATASETS

#: The package version (also in pyproject.toml and CITATION.cff).
__version__ = "0.2.0"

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
