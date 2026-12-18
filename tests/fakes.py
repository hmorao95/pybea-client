"""This module provides fakes shared by the tests: a fixture-backed session and a recording clock."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For reading and serving the canned answers
from pathlib import Path  # For the fixture files
from typing import Any  # For type hints

import requests  # For the fake session and its responses

from pybea import client  # For the API base URL

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[1]
KEY = "fake0000-1111-2222-3333-44444444abcd"


def _load(name: str) -> dict[str, Any]:
    """This function reads one fixture."""
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def _route(params: dict[str, str]) -> str:  # ruff: ignore[complex-structure, too-many-return-statements] - one branch per fixture
    """This function picks the fixture for a request."""
    method = params["method"]
    dataset = params.get("DatasetName", "")
    if method == "GetDatasetList":
        return "datasets.json"
    if method == "GetParameterList":
        return "parameters_regional.json"
    if method == "GetParameterValues":
        return "values_intlservtrade_tradedirection.json"
    if method == "GetParameterValuesFiltered":
        if dataset == "NIPA":
            return "error_filtered_not_supported.json"
        return "filtered_regional_linecode.json"
    if dataset == "NIPA":
        if params.get("Frequency") == "M":
            return "data_nipa_t20600_monthly.json"
        return "data_nipa_t10101.json"
    if dataset == "Regional":
        if params.get("TableName") == "CAINC5N":
            return "data_regional_markers.json"
        return "data_regional_cainc1.json"
    if dataset == "ITA":
        return "data_ita_balgds_china.json"
    if dataset == "GDPbyIndustry":
        if params.get("Industry") == "NONE":
            return "error_gdpbyindustry_detail.json"
        return "data_gdpbyindustry.json"
    return "error_invalid_userid.json"


def _response(
    body: bytes | str, status: int = 200, headers: dict[str, str] | None = None
) -> requests.Response:
    """This function builds a real ``requests.Response``."""
    resp = requests.Response()
    resp.status_code = status
    resp._content = body.encode() if isinstance(body, str) else body
    resp.headers.update(headers or {})
    resp.url = client.BASE_URL
    return resp


class FakeSession(requests.Session):
    """This class is a session that answers from fixtures, or from a queue of canned answers."""

    def __init__(self) -> None:
        """This method starts with no requests and no queued answers."""
        super().__init__()
        self.calls: list[dict[str, str]] = []
        self.queue: list[requests.Response | Exception] = []
        self.overrides: dict[str, dict[str, Any]] = {}

    def get(self, url: str | bytes, **kwargs: Any) -> requests.Response:
        """This method answers one GET and runs the response hooks, as requests does."""
        params = dict(kwargs.get("params") or [])
        self.calls.append(params)
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            resp = item
        else:
            name = _route(params)
            body = self.overrides.get(name) or _load(name)
            resp = _response(json.dumps(body))
        for hook in (kwargs.get("hooks") or {}).get("response", []):
            hook(resp)
        return resp


class _Clock:
    """This class is a fake monotonic clock whose sleeps advance it and are recorded."""

    def __init__(self) -> None:
        """This method starts at an arbitrary time with no sleeps."""
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """This method returns the fake time."""
        return self.t

    def sleep(self, seconds: float) -> None:
        """This method records a sleep and moves the clock on."""
        self.sleeps.append(seconds)
        self.t += seconds

    async def asleep(self, seconds: float) -> None:
        """This method is the async twin of :meth:`sleep`."""
        self.sleep(seconds)
