"""Tests for :mod:`pybea.exceptions`."""

from __future__ import annotations

from wrapkit import http

from pybea import BEAError, QuotaExhausted, exceptions


def test_bea_error_keeps_code_and_status() -> None:
    """BEAError is a RuntimeError carrying BEA's code and the HTTP status."""
    error = BEAError("Invalid API UserId.", code="1", status=200)
    assert isinstance(error, RuntimeError)
    assert str(error) == "Invalid API UserId."
    assert (error.code, error.status) == ("1", 200)
    assert exceptions.BEAError is BEAError


def test_quota_exhausted_is_wrapkits() -> None:
    """QuotaExhausted is re-exported from wrapkit."""
    assert QuotaExhausted is http.QuotaExhausted is exceptions.QuotaExhausted
