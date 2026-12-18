"""This module tests :mod:`pybea.parsing`: BEA's answers and error objects."""

from __future__ import annotations  # For postponed evaluation of annotations

from pybea import parsing  # For the answer parsers


def test_api_error_ignores_non_errors() -> None:
    """This function checks that answers that are not error objects give None."""
    assert parsing._api_error(None) is None
    assert parsing._api_error({"BEAAPI": []}) is None
    assert parsing._api_error({"BEAAPI": {"Results": {"Data": []}}}) is None
    assert parsing._results({"BEAAPI": "x"}) == []
