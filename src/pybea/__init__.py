"""
This module is the public package interface for :mod:`pybea`.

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

from __future__ import annotations  # For postponed evaluation of annotations

from pybea.cli import main  # For re-exporting the CLI entry point
from pybea.client import (
    BASE_URL,  # For re-exporting the API base URL
    BEA,  # For re-exporting the client
    BEA_LIMIT,  # For re-exporting BEA's published limits
    MAX_BYTES_PER_MINUTE,  # For re-exporting the byte budget
    MAX_ERRORS_PER_MINUTE,  # For re-exporting the error budget
    NOTICE,  # For re-exporting the BEA notice
    RATE_LIMIT,  # For re-exporting the request limit
)
from pybea.exceptions import BEAError, QuotaExhausted  # For re-exporting the exceptions
from pybea.query import DATASETS  # For re-exporting the dataset names

#: The package version (also in pyproject.toml and CITATION.cff).
__version__ = "0.3.0"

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
