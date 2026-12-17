"""Tests for :mod:`pybea.__main__` (``python -m pybea``)."""

from __future__ import annotations

import runpy
import sys

import pytest


def test_python_m_runs_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``python -m pybea`` runs the same CLI as the console script."""
    monkeypatch.setattr(sys, "argv", ["bea", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("pybea", run_name="__main__")
    assert excinfo.value.code == 0
    assert "--log_level" in capsys.readouterr().err  # Fire prints help on stderr
