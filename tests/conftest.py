"""This module provides shared pytest fixtures for the whole suite."""

from __future__ import annotations  # For postponed evaluation of annotations

import asyncio  # For patching the async sleep
import time  # For patching the clock and sleep

import pytest  # For fixtures and monkeypatching

import pybea.client  # For resetting the shared limits
from pybea import BEA  # For the client the fixtures build
from pybea import cli as cli_module  # For the CLI facade
from tests.fakes import FakeSession, _Clock  # For the fake session and clock

# wrapkit's fixtures (fresh throttle histories, among others).
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def fresh_limits(
    wrapkit_fresh_throttles: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    This function gives every test an empty shared throttle history and fresh byte/error meters.

    Throttles and meters keyed by host are shared per process, so without this
    a request in one test would make the first request of the next test wait,
    and errors counted in one test would count in the next.

    Args:
        wrapkit_fresh_throttles (None): wrapkit's fixture that clears the
            shared throttle histories before and after the test.
        monkeypatch (pytest.MonkeyPatch): Restores the real meters afterwards.
    """
    monkeypatch.setattr(pybea.client, "_METERS", {})


@pytest.fixture(autouse=True)
def fake_key(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    This function sets a fake BEA_API_KEY for every test but the live one.

    Args:
        request (pytest.FixtureRequest): Tells whether the test is marked live.
        monkeypatch (pytest.MonkeyPatch): Restores the environment afterwards.
    """
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv("BEA_API_KEY", "fake0000-1111-2222-3333-44444444abcd")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """This function replaces the clock and the sleeps with a recording fake."""
    fake = _Clock()
    monkeypatch.setattr(time, "monotonic", fake.monotonic)
    monkeypatch.setattr(time, "sleep", fake.sleep)
    monkeypatch.setattr(asyncio, "sleep", fake.asleep)
    return fake


@pytest.fixture
def session(clock: _Clock) -> FakeSession:
    """This function returns a fake session (with the fake clock, so the throttle never really sleeps)."""
    return FakeSession()


@pytest.fixture
def bea(session: FakeSession) -> BEA:
    """This function returns a client on the fake session."""
    return BEA(session=session)


@pytest.fixture
def cli(bea: BEA) -> cli_module._Cli:
    """This function returns a CLI facade on the fake client."""
    facade = cli_module._Cli()
    facade._bea = bea
    return facade
