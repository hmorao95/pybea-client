"""This module tests :mod:`pybea.query`: dataset names and query parameters."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For values given as a Series, an Index or an array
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


@pytest.mark.parametrize(
    "value",
    [
        pd.Series(["01001", "48301"], index=[7, 9]),
        pd.Index(["01001", "48301"]),
        pd.Series(["01001", "48301"]).to_numpy(),
        {"01001": 1, "48301": 2},
        {"01001": 1, "48301": 2}.keys(),
        (code for code in ("01001", "48301")),
    ],
)
def test_param_value_joins_any_collection(value: object) -> None:
    """This function checks that a Series, an array, dict keys or a generator count as a list."""
    assert query._param_value(value) == "01001,48301"


@pytest.mark.parametrize("value", [[], (), set(), {}, pd.Series(dtype=str), iter([])])
def test_query_refuses_an_empty_collection(value: object) -> None:
    """This function checks that an empty selection raises instead of reaching BEA as no selection."""
    with pytest.raises(ValueError, match="GeoFips holds no value"):
        query._query({"TableName": "CAINC1", "GeoFips": value})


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
