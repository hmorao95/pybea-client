"""This module tests :mod:`pybea.frames`: values, period labels and dates."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For building the test frames
import pytest  # For approximate comparisons

from pybea import frames  # For the frame helpers


def test_numbers_keep_markers_as_flags() -> None:
    """This function checks that text with commas becomes numbers; markers become NaN with a flag."""
    numbers, flags = frames._numbers(pd.Series(["1,234.5", "(D)", "", None]))
    assert numbers.iloc[0] == pytest.approx(1234.5)
    assert numbers.iloc[1:].isna().all()
    assert flags.iloc[1] == "(D)"


def test_period_labels_and_frequency() -> None:
    """This function checks that year and quarter columns build labels; labels tell their frequency."""
    frame = pd.DataFrame({"Year": ["2024", "2024"], "Quarter": ["I", "4"]})
    assert frames._labels(frame).tolist() == ["2024Q1", "2024Q4"]
    assert [frames._frequency(x) for x in ("2024", "2024Q3", "2024M07", "x")] == [
        "A",
        "Q",
        "M",
        None,
    ]


def test_unreadable_label_gives_nat() -> None:
    """This function checks that a label that is not a period gives NaT, not an error."""
    dates = frames._dates(pd.Series(["2024M07", "later"]))
    assert dates.iloc[0] == pd.Timestamp("2024-07-01")
    assert pd.isna(dates.iloc[1])
