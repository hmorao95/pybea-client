"""This module tests :mod:`pybea.parsing`: BEA's answers and error objects."""

from __future__ import annotations  # For postponed evaluation of annotations

from pybea import parsing  # For the answer parsers


def test_api_error_ignores_non_errors() -> None:
    """This function checks that answers that are not error objects give None."""
    assert parsing._api_error(None) is None
    assert parsing._api_error({"BEAAPI": []}) is None
    assert parsing._api_error({"BEAAPI": {"Results": {"Data": []}}}) is None
    assert parsing._results({"BEAAPI": "x"}) == []


def test_api_error_repeats_every_reason() -> None:
    """This function checks that several errors, the key ``error`` and further keys reach the message."""
    listed = [
        {"number": "1", "error": "TableName entered is invalid"},
        {"number": "2", "error": "Year entered is invalid"},
    ]
    assert parsing._api_error({"BEAAPI": {"Results": {"Error": listed}}}) == (
        None,
        "TableName entered is invalid; Year entered is invalid",
    )
    single = {
        "APIErrorCode": "40",
        "APIErrorDescription": "Parameters are missing.",
        "AdditionalDetails": "GeoFips entered is invalid",
    }
    assert parsing._api_error({"BEAAPI": {"Error": single}}) == (
        "40",
        "Parameters are missing. AdditionalDetails: GeoFips entered is invalid",
    )
    for detail in ("No data exist", {"Description": "No data exist"}):
        error = {
            "APIErrorCode": "3",
            "APIErrorDescription": "Bad.",
            "ErrorDetail": detail,
        }
        assert parsing._api_error({"BEAAPI": {"Error": error}}) == (
            "3",
            "Bad. No data exist",
        )
    assert parsing._api_error({"BEAAPI": {"Error": {"APIErrorCode": "5"}}}) == (
        "5",
        "unknown error",
    )
