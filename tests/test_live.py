"""
This module holds one test against the real BEA API.

It is marked ``live``, deselected by default, and skips without ``BEA_API_KEY``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For the API key in the environment

import pytest  # For the live marker and skip

from pybea import BEA  # For the live client


@pytest.mark.live
def test_live_smoke() -> None:
    """This function sends one small request to the real API (needs BEA_API_KEY; skipped without it)."""
    if not os.environ.get("BEA_API_KEY"):
        pytest.skip("BEA_API_KEY is not set")
    bea = BEA()
    frame = bea.nipa("T10101", frequency="A", year=2024, tidy=True)
    assert not frame.empty
    assert {"A191RL"} <= set(frame["variable"])
    assert frame["value"].notna().any()
