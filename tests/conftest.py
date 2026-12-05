"""Shared pytest fixtures for the whole suite."""

from __future__ import annotations

import pytest
import wrapkit.http

import pybea.core


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Give every test an empty shared throttle history and fresh byte/error meters.

    Throttles and meters keyed by host are shared per process, so without this
    a request in one test would make the first request of the next test wait,
    and errors counted in one test would count in the next.

    Args:
        monkeypatch (pytest.MonkeyPatch): Restores the real registries afterwards.
    """
    monkeypatch.setattr(wrapkit.http, "_SHARED", {})
    monkeypatch.setattr(pybea.core, "_METERS", {})


@pytest.fixture(autouse=True)
def fake_key(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Set a fake BEA_API_KEY for every test but the live one.

    Args:
        request (pytest.FixtureRequest): Tells whether the test is marked live.
        monkeypatch (pytest.MonkeyPatch): Restores the environment afterwards.
    """
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv("BEA_API_KEY", "fake0000-1111-2222-3333-44444444abcd")
