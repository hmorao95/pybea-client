"""This module tests :mod:`pybea.query`: dataset names and query parameters."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For raises

from pybea import query  # For the query helpers


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def test_param_value_joins_lists() -> None:
    """This function checks that several values are joined with commas."""
    assert query._param_value([2023, 2024]) == "2023,2024"
    assert query._param_value(("A", "Q")) == "A,Q"
    assert query._param_value(range(2020, 2023)) == "2020,2021,2022"
    assert query._param_value({"Q", "A"}) == "A,Q"
    assert query._param_value(" T10101 ") == "T10101"
    assert query._param_value(3) == "3"


def test_query_drops_none_and_rejects_reserved() -> None:
    """This function checks that None values are left out; the key, method and format cannot be passed."""
    assert query._query({"Year": None, "TableName": "T10101"}) == [
        ("TableName", "T10101")
    ]
    with pytest.raises(ValueError, match="set by the client"):
        query._query({"UserID": "x"})


def test_dataset_names() -> None:
    """This function checks that known datasets get BEA's spelling; unknown ones pass; empty is an error."""
    assert query._dataset("gdpbyindustry") == "GDPbyIndustry"
    assert query._dataset(" NewThing ") == "NewThing"
    with pytest.raises(ValueError, match="No dataset"):
        query._dataset(" ")
