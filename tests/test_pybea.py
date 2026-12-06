"""Unit tests for :mod:`pybea`.

The tests never touch the network. A fake ``requests`` session answers from the
JSON files in ``tests/fixtures`` (see ``tests/fixtures/NOTICE.md``), runs the
response hooks the client passes (so the byte and error meter sees every
attempt) and records each request's parameters. One test marked ``live`` hits
the real API; it is deselected by default and skips without ``BEA_API_KEY``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import fire
import pandas as pd
import pytest
import requests
from wrapkit.http import RateLimitError

import pybea
from pybea import BEA, BEAError, QuotaExhausted, core

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[1]
KEY = "fake0000-1111-2222-3333-44444444abcd"


def _load(name: str) -> dict[str, Any]:
    """Read one fixture."""
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def _route(params: dict[str, str]) -> str:  # ruff: ignore[complex-structure, too-many-return-statements] - one branch per fixture
    """Pick the fixture for a request."""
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
    """Build a real ``requests.Response``."""
    resp = requests.Response()
    resp.status_code = status
    resp._content = body.encode() if isinstance(body, str) else body
    resp.headers.update(headers or {})
    resp.url = core.BASE_URL
    return resp


class FakeSession(requests.Session):
    """A session that answers from fixtures, or from a queue of canned answers."""

    def __init__(self) -> None:
        """Start with no requests and no queued answers."""
        super().__init__()
        self.calls: list[dict[str, str]] = []
        self.queue: list[requests.Response | Exception] = []
        self.overrides: dict[str, dict[str, Any]] = {}

    def get(self, url: str | bytes, **kwargs: Any) -> requests.Response:
        """Answer one GET and run the response hooks, as requests does."""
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
    """A fake monotonic clock whose sleeps advance it and are recorded."""

    def __init__(self) -> None:
        """Start at an arbitrary time with no sleeps."""
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Return the fake time."""
        return self.t

    def sleep(self, seconds: float) -> None:
        """Record a sleep and move the clock on."""
        self.sleeps.append(seconds)
        self.t += seconds

    async def asleep(self, seconds: float) -> None:
        """Async twin of :meth:`sleep`."""
        self.sleep(seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Replace the clock and the sleeps with a recording fake."""
    fake = _Clock()
    monkeypatch.setattr(time, "monotonic", fake.monotonic)
    monkeypatch.setattr(time, "sleep", fake.sleep)
    monkeypatch.setattr(asyncio, "sleep", fake.asleep)
    return fake


@pytest.fixture
def session(clock: _Clock) -> FakeSession:
    """A fake session (with the fake clock, so the throttle never really sleeps)."""
    return FakeSession()


@pytest.fixture
def bea(session: FakeSession) -> BEA:
    """A client on the fake session."""
    return BEA(session=session)


@pytest.fixture
def cli(bea: BEA) -> core._Cli:
    """A CLI facade on the fake client."""
    facade = core._Cli()
    facade._bea = bea
    return facade


# --------------------------------------------------------------------------- #
# Constants and terms
# --------------------------------------------------------------------------- #
def test_limit_constants() -> None:
    """The request limit is 100 a minute, with its source; bytes and errors too."""
    assert pybea.BEA_LIMIT is core.BEA_LIMIT is pybea.RATE_LIMIT
    assert core.BEA_LIMIT.per_minute == 100
    assert core.BEA_LIMIT.interval == pytest.approx(0.6)
    assert "bea_web_service_api_user_guide.pdf" in core.BEA_LIMIT.source
    assert "2026-12-05" in core.BEA_LIMIT.source
    assert pybea.MAX_BYTES_PER_MINUTE == 100_000_000
    assert pybea.MAX_ERRORS_PER_MINUTE == 30


def test_notice_is_verbatim_everywhere() -> None:
    """BEA's notice is exported and shown in the README, the CLI help and docs."""
    notice = (
        "This product uses the Bureau of Economic Analysis (BEA) Data API but is "
        "not endorsed or certified by BEA."
    )
    assert notice == pybea.NOTICE
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert notice in readme
    assert notice in " ".join((core._Cli.__doc__ or "").split())
    docs = " ".join((ROOT / "docs" / "index.md").read_text(encoding="utf-8").split())
    assert notice in docs


def _file_version(path: Path, pattern: str) -> str:
    """Return the first version captured by ``pattern`` in ``path``."""
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_pyproject_citation_and_readme_versions_agree() -> None:
    """pyproject.toml, CITATION.cff and the README citation carry one version."""
    pyproject = _file_version(ROOT / "pyproject.toml", r'^version = "([^"]+)"')
    citation = _file_version(ROOT / "CITATION.cff", r'^version:\s*"?([^"\s]+)"?')
    readme = _file_version(ROOT / "README.md", r"\*pybea-client\* \(v([^)]+)\)")
    assert pyproject == citation == readme


# --------------------------------------------------------------------------- #
# Key handling and redaction
# --------------------------------------------------------------------------- #
def test_missing_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a key, a network call fails with the sign-up link."""
    monkeypatch.delenv("BEA_API_KEY")
    with pytest.raises(ValueError, match=r"apps\.bea\.gov/API/signup"):
        BEA(session=FakeSession()).datasets()


def test_key_from_environment_is_sent_first(bea: BEA, session: FakeSession) -> None:
    """The key comes from BEA_API_KEY and travels as UserID with JSON format."""
    bea.datasets()
    assert session.calls == [
        {"UserID": KEY, "method": "GetDatasetList", "ResultFormat": "JSON"}
    ]


def test_repr_hides_key() -> None:
    """The repr says whether a key is set, never the key."""
    assert KEY not in repr(BEA())
    assert "key=set" in repr(BEA())


def test_transport_error_is_retried_and_redacted(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """A dropped connection is retried; the last error is raised with the key masked."""
    session.queue = [
        requests.ConnectionError(f"failed for {core.BASE_URL}?UserID={KEY}")
        for _ in range(5)
    ]
    with pytest.raises(requests.ConnectionError) as info:
        bea.datasets()
    assert KEY not in str(info.value)
    assert "UserID=***" in str(info.value)
    assert len(session.calls) == 5


def test_logs_never_show_key(bea: BEA, caplog: pytest.LogCaptureFixture) -> None:
    """Debug lines leave the key out; HTTP library lines with it are masked."""
    caplog.set_level(logging.DEBUG)
    bea.datasets()
    logging.getLogger("urllib3.connectionpool").debug(
        "GET /api/data?UserID=%s&method=x", KEY
    )
    logging.getLogger("pybea").warning("key %s leaked", KEY)
    logging.getLogger("pybea").warning("echoed %s", KEY.upper())
    assert KEY not in caplog.text
    assert KEY.upper() not in caplog.text
    assert "UserID=***" in caplog.text


def test_echoed_request_never_returned(bea: BEA) -> None:
    """The echoed Request block (which repeats the key) is dropped."""
    results = bea._request("GetDatasetList")
    assert all("Request" not in r for r in results)
    assert KEY not in json.dumps(results)


# --------------------------------------------------------------------------- #
# Metadata
# --------------------------------------------------------------------------- #
def test_datasets(bea: BEA) -> None:
    """GetDatasetList answers one row per dataset."""
    frame = bea.datasets()
    assert list(frame.columns) == ["DatasetName", "DatasetDescription"]
    assert "GDPbyIndustry" in set(frame["DatasetName"])
    assert set(frame["DatasetName"]) == set(core.DATASETS)


def test_metadata_is_memoised(bea: BEA, session: FakeSession) -> None:
    """A metadata list is fetched once per client; callers get copies."""
    first = bea.parameters("regional")
    first.loc[0, "ParameterName"] = "changed"
    second = bea.parameters("Regional")
    assert second.loc[0, "ParameterName"] == "GeoFips"
    assert len(session.calls) == 1
    assert session.calls[0]["DatasetName"] == "Regional"


def test_parameter_values(bea: BEA, session: FakeSession) -> None:
    """GetParameterValues answers Key and Desc rows."""
    frame = bea.parameter_values("intlservtrade", "TradeDirection")
    assert list(frame["Key"]) == ["Balance", "Exports", "Imports", "SupplementalIns"]
    assert session.calls[0]["DatasetName"] == "IntlServTrade"
    assert session.calls[0]["ParameterName"] == "TradeDirection"


def test_parameter_values_filtered(bea: BEA, session: FakeSession) -> None:
    """Filters travel as parameters."""
    frame = bea.parameter_values_filtered("Regional", "LineCode", TableName="SAINC1")
    assert list(frame["Key"]) == ["1", "2", "3"]
    assert session.calls[0]["TargetParameter"] == "LineCode"
    assert session.calls[0]["TableName"] == "SAINC1"


def test_filtered_not_supported_is_bea_error(bea: BEA) -> None:
    """Error 34 (method not implemented on the dataset) becomes BEAError."""
    with pytest.raises(BEAError, match="34") as info:
        bea.parameter_values_filtered("NIPA", "Year", TableName="T10101")
    assert info.value.code == "34"
    assert info.value.status == 200


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def test_param_value_joins_lists() -> None:
    """Several values are joined with commas."""
    assert core._param_value([2023, 2024]) == "2023,2024"
    assert core._param_value(("A", "Q")) == "A,Q"
    assert core._param_value(range(2020, 2023)) == "2020,2021,2022"
    assert core._param_value({"Q", "A"}) == "A,Q"
    assert core._param_value(" T10101 ") == "T10101"
    assert core._param_value(3) == "3"


def test_query_drops_none_and_rejects_reserved() -> None:
    """None values are left out; the key, method and format cannot be passed."""
    assert core._query({"Year": None, "TableName": "T10101"}) == [
        ("TableName", "T10101")
    ]
    with pytest.raises(ValueError, match="set by the client"):
        core._query({"UserID": "x"})


def test_dataset_names() -> None:
    """Known datasets get BEA's spelling; unknown ones pass; empty is an error."""
    assert core._dataset("gdpbyindustry") == "GDPbyIndustry"
    assert core._dataset(" NewThing ") == "NewThing"
    with pytest.raises(ValueError, match="No dataset"):
        core._dataset(" ")


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_regional_default_shape(bea: BEA, session: FakeSession) -> None:
    """BEA columns are kept; date first, numbers parsed, notes attached."""
    frame = bea.regional("CAINC1", 3, geo_fips="DE", year=2014)
    call = session.calls[0]
    assert call["DatasetName"] == "Regional"
    assert (call["TableName"], call["LineCode"], call["GeoFips"], call["Year"]) == (
        "CAINC1",
        "3",
        "DE",
        "2014",
    )
    assert list(frame.columns[:2]) == ["date", "Code"]
    assert frame["date"].iloc[0] == pd.Timestamp("2014-01-01")
    assert frame["DataValue"].tolist() == [45359.0, 37285.0, 48080.0, 44738.0]
    assert str(frame["UNIT_MULT"].dtype) == "Int64"
    assert frame["flag"].isna().all()
    assert frame.attrs["notes"]["2"].startswith("Per capita personal income")


def test_markers_become_nan_with_flag(bea: BEA) -> None:
    """(D), (NA) and ... become NaN with the marker kept; commas are thousands."""
    frame = bea.regional("CAINC5N", 500, geo_fips="AL", year=[2023, 2024])
    assert frame["DataValue"].iloc[0] == pytest.approx(1234.0)
    assert frame["flag"].tolist()[:4] == [pd.NA, "(D)", "(NA)", "..."]
    assert pd.isna(frame["DataValue"].iloc[1:]).all()
    assert pd.isna(frame["flag"].iloc[4])  # blank: missing, no flag
    assert frame["UNIT_MULT"].tolist() == [3] * 5
    # GeoFips codes keep their leading zeros.
    assert frame["GeoFips"].iloc[0] == "01001"


def test_nipa_tidy(bea: BEA, session: FakeSession) -> None:
    """NIPA in the tidy shape: SeriesCode is the variable, frequency is derived."""
    frame = bea.nipa("T10101", frequency=["A", "Q"], year=[2023, 2024], tidy=True)
    assert session.calls[0]["Frequency"] == "A,Q"
    assert list(frame.columns) == [
        "date",
        "table_name",
        "line_number",
        "line_description",
        "metric_name",
        "frequency",
        "variable",
        "value",
        "unit",
        "unit_mult",
        "flag",
        "note_ref",
    ]
    gdp = frame[frame["variable"] == "A191RL"]
    assert gdp["frequency"].tolist() == ["A", "A", "Q", "Q"]
    assert gdp["date"].tolist() == [
        pd.Timestamp("2023-01-01"),
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-07-01"),
        pd.Timestamp("2024-10-01"),
    ]
    assert gdp["value"].tolist() == [2.9, 2.8, 3.1, 2.4]
    assert gdp["unit"].iloc[0] == "Percent change, annual rate"
    assert frame["note_ref"].iloc[0] == "T10101"
    assert "Table 1.1.1" in frame.attrs["notes"]["T10101"]


def test_monthly_periods_and_commas(bea: BEA) -> None:
    """2024M07 parses to July; 24,563,101 to a number; UNIT_MULT is exposed."""
    frame = bea.nipa("T20600", frequency="M", year=2024)
    assert frame["date"].dt.month.tolist() == [7, 8, 9]
    assert frame["DataValue"].iloc[0] == pytest.approx(24563101.0)
    assert frame["UNIT_MULT"].iloc[0] == 6
    tidy = core._to_tidy(frame, "NIPA")
    assert tidy["frequency"].unique().tolist() == ["M"]
    assert tidy["unit_mult"].iloc[0] == 6


def test_ita_tidy(bea: BEA) -> None:
    """ITA: TimeSeriesId is the variable, Frequency kept, Year dropped, blanks NaN."""
    frame = bea.ita("BalGds", "China", "A", [2011, 2012, 2013], tidy=True)
    assert "year" not in frame.columns
    assert frame["frequency"].unique().tolist() == ["A"]
    assert frame["variable"].unique().tolist() == ["TSI_ItaBalGds_China_A"]
    assert frame["value"].iloc[0] == pytest.approx(-295250.0)
    assert pd.isna(frame["value"].iloc[2])
    assert pd.isna(frame["flag"].iloc[2])
    assert frame["unit"].iloc[0] == "USD"


def test_gdp_by_industry_list_results(bea: BEA, session: FakeSession) -> None:
    """GDPbyIndustry sends Results as a list and periods as Year and Quarter."""
    frame = bea.gdp_by_industry(1, ["A", "Q"], 2024, ["11", "GDP"])
    assert session.calls[0]["Industry"] == "11,GDP"
    assert frame["date"].tolist() == [
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-04-01"),
        pd.Timestamp("2024-01-01"),
    ]
    assert frame["DataValue"].iloc[3] == pytest.approx(29184.9)
    tidy = core._to_tidy(frame, "GDPbyIndustry")
    assert "industry_description" in tidy.columns
    assert set(tidy["variable"]) == {"1"}
    assert "quarter" not in tidy.columns


def test_gdp_by_industry_error_detail(bea: BEA) -> None:
    """An error inside a list of Results, with its ErrorDetail, is raised."""
    with pytest.raises(BEAError, match="No data exist for selected criteria"):
        bea.gdp_by_industry(1, "A", 2024, "NONE")


def test_other_helpers_send_their_parameters(bea: BEA, session: FakeSession) -> None:
    """IIP, IntlServTrade and IntlServSTA send BEA's parameter names."""
    with pytest.raises(BEAError):  # the fake has no data for these
        bea.iip("FinAssetsExclFinDeriv", "Pos", "A", 2024)
    with pytest.raises(BEAError):
        bea.intl_serv_trade("Telecom", "Exports", "UsParents", "AllCountries", 2024)
    with pytest.raises(BEAError):
        bea.intl_serv_sta("Mofas", "AllForeign", "RetailTrade", "India", 2024)
    assert session.calls[0]["TypeOfInvestment"] == "FinAssetsExclFinDeriv"
    assert session.calls[0]["Component"] == "Pos"
    assert session.calls[1]["TradeDirection"] == "Exports"
    assert session.calls[1]["Affiliation"] == "UsParents"
    assert session.calls[2]["Channel"] == "Mofas"
    assert session.calls[2]["Destination"] == "AllForeign"


def test_none_parameters_are_left_out(bea: BEA, session: FakeSession) -> None:
    """A helper's None parameters are not sent (BEA's defaults apply)."""
    bea.ita("BalGds")
    assert set(session.calls[0]) == {
        "UserID",
        "method",
        "ResultFormat",
        "DatasetName",
        "Indicator",
    }


def test_empty_data(bea: BEA, session: FakeSession) -> None:
    """An answer without Data gives empty frames in both shapes."""
    session.overrides["data_nipa_t10101.json"] = {"BEAAPI": {"Results": {"Data": []}}}
    frame = bea.nipa("T10101", "A", 2024)
    assert frame.empty
    assert list(frame.columns) == ["date"]
    tidy = bea.nipa("T10101", "A", 2024, tidy=True)
    assert tidy.empty
    assert list(tidy.columns)[-4:] == ["unit", "unit_mult", "flag", "note_ref"]


def test_as_polars(bea: BEA) -> None:
    """as_polars returns a polars frame."""
    frame = bea.nipa("T10101", "A", 2024, tidy=True, as_polars=True)
    assert type(frame).__module__.startswith("polars")
    assert frame.height == 8


def test_get_data_any_dataset(bea: BEA, session: FakeSession) -> None:
    """get_data takes BEA's parameter names for any dataset."""
    frame = bea.get_data("nipa", TableName="T10101", Frequency="A", Year=2024)
    assert session.calls[0]["DatasetName"] == "NIPA"
    assert not frame.empty


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
def test_invalid_userid_at_http_200(bea: BEA, session: FakeSession) -> None:
    """An error in the body of an HTTP 200 answer is raised and counted."""
    with pytest.raises(BEAError, match="Invalid API UserId") as info:
        bea.get_data("Unknown")
    assert info.value.code == "1"
    assert len(bea._meter.errors) == 1


def test_lockout_is_retried_after_retry_after(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """A 429 (error 7) is waited out by its Retry-After, then retried."""
    session.queue = [
        _response(json.dumps(_load("error_lockout.json")), 429, {"Retry-After": "59"})
    ]
    assert not bea.datasets().empty
    assert pytest.approx(59.0) in clock.sleeps
    assert len(session.calls) == 2
    assert len(bea._meter.errors) == 1  # the 429 counted by the hook


def test_lockout_too_long_raises(bea: BEA, session: FakeSession) -> None:
    """A Retry-After beyond 120 s is not waited out: BEAError says so."""
    session.queue = [
        _response(json.dumps(_load("error_lockout.json")), 429, {"Retry-After": "600"})
    ]
    with pytest.raises(BEAError, match="Retry-After: 600") as info:
        bea.datasets()
    assert info.value.code == "7"
    assert info.value.status == 429
    assert len(bea._meter.errors) == 1  # not counted twice


def test_lockout_without_retry_after(bea: BEA, session: FakeSession) -> None:
    """Error 7 at HTTP 200 still explains the lockout."""
    session.overrides["datasets.json"] = _load("error_lockout.json")
    with pytest.raises(BEAError, match="locks the UserID out for a while\\."):
        bea.datasets()


def test_error_directly_under_beaapi(bea: BEA, session: FakeSession) -> None:
    """An Error object directly under BEAAPI is found too."""
    session.overrides["datasets.json"] = {
        "BEAAPI": {"Error": {"APIErrorCode": "3", "APIErrorDescription": "Bad."}}
    }
    with pytest.raises(BEAError, match="error 3"):
        bea.datasets()


def test_non_json_answer(bea: BEA, session: FakeSession) -> None:
    """A 200 answer that is not JSON is a BEAError, with the key masked."""
    session.queue = [_response(f"<html>oops UserID={KEY}</html>")]
    with pytest.raises(BEAError, match="not JSON") as info:
        bea.datasets()
    assert KEY not in str(info.value)


def test_http_error_without_bea_error(bea: BEA, session: FakeSession) -> None:
    """A 404 without a BEA error object raises HTTPError, key masked."""
    session.queue = [_response("not found", 404)]
    with pytest.raises(requests.HTTPError) as info:
        bea.datasets()
    assert KEY not in str(info.value)


def test_api_error_ignores_non_errors() -> None:
    """Answers that are not error objects give None."""
    assert core._api_error(None) is None
    assert core._api_error({"BEAAPI": []}) is None
    assert core._api_error({"BEAAPI": {"Results": {"Data": []}}}) is None
    assert core._results({"BEAAPI": "x"}) == []


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #
def test_requests_are_spaced_to_the_limit(bea: BEA, clock: _Clock) -> None:
    """Two requests leave 0.6 s apart (100 a minute)."""
    bea.datasets()
    bea.parameters("Regional")
    assert clock.sleeps == [pytest.approx(0.6)]


def test_faster_rate_is_refused() -> None:
    """A rate above 100 a minute raises RateLimitError; a slower one is fine."""
    with pytest.raises(RateLimitError):
        BEA(requests_per_second=2.0)
    assert BEA(requests_per_second=1.0)._throttle.interval == pytest.approx(1.0)


def test_errors_limit_stops_before_sending(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """After 30 errors in a minute no request is sent; the window then frees up."""
    for _ in range(30):
        bea._meter.record_error()
    with pytest.raises(QuotaExhausted, match="30 errors a minute"):
        bea.datasets()
    assert session.calls == []
    clock.t += 61
    assert not bea.datasets().empty


def test_bytes_limit_stops_before_sending(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """After 100 MB in a minute no request is sent; the window then frees up."""
    bea._meter.record_bytes(60_000_000)
    bea.datasets()  # below the limit: sent
    bea._meter.record_bytes(40_000_000)
    with pytest.raises(QuotaExhausted, match="100 MB of data a minute"):
        bea.parameters("Regional")
    assert len(session.calls) == 1
    clock.t += 61
    bea.parameters("Regional")
    assert len(session.calls) == 2


def test_bytes_are_counted_per_answer(bea: BEA) -> None:
    """Every answer's body counts towards the byte limit."""
    bea.datasets()
    size = len(json.dumps(_load("datasets.json")).encode())
    assert sum(n for _, n in bea._meter.received) == size


def test_meter_is_shared_by_clients(session: FakeSession) -> None:
    """Two clients draw on one meter, as BEA counts per UserID."""
    first, second = BEA(session=session), BEA(session=session)
    assert first._meter is second._meter


def test_error_limit_applies_to_retries(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """Retries check the limits too: a 503 storm stops once 30 errors are counted."""
    for _ in range(28):
        bea._meter.record_error()
    session.queue = [_response("busy", 503) for _ in range(5)]
    with pytest.raises(QuotaExhausted):
        bea.datasets()
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- #
# Export and incremental updates
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("to_csv", ".csv"),
        ("to_excel", ".xlsx"),
        ("to_parquet", ".parquet"),
        ("to_json", ".json"),
    ],
)
def test_writers(bea: BEA, tmp_path: Path, method: str, suffix: str) -> None:
    """Each writer fetches and writes its format."""
    path = getattr(bea, method)(
        tmp_path / f"nipa{suffix}",
        "NIPA",
        TableName="T10101",
        Frequency="A,Q",
        Year=2024,
        tidy=True,
        as_polars=True,  # ignored: files are written from pandas
    )
    assert path.exists()
    assert path.stat().st_size > 0


def test_update_csv_cycle(bea: BEA, session: FakeSession, tmp_path: Path) -> None:
    """First run writes all, a second adds nothing, a revision is upserted."""
    path = tmp_path / "nipa.csv"
    args = {"TableName": "T10101", "Frequency": "A,Q", "Year": 2024}
    assert len(bea.update_csv(path, "NIPA", **args)) == 8
    assert bea.update_csv(path, "NIPA", **args).empty
    revised = _load("data_nipa_t10101.json")
    revised["BEAAPI"]["Results"]["Data"][0]["DataValue"] = "3.0"
    revised["BEAAPI"]["Results"]["Data"][1]["LineDescription"] = "GDP, renamed"
    session.overrides["data_nipa_t10101.json"] = revised
    changed = bea.update_csv(path, "NIPA", **args)
    assert len(changed) == 2
    stored = pd.read_csv(path, dtype=str)
    assert len(stored) == 8
    assert "GDP, renamed" in set(stored["LineDescription"])


def test_update_csv_tidy(bea: BEA, tmp_path: Path) -> None:
    """The tidy shape keys on dimensions, variable and date."""
    path = tmp_path / "ita.csv"
    assert len(bea.update_csv(path, "ITA", Indicator="BalGds", tidy=True)) == 3
    assert bea.update_csv(path, "ITA", Indicator="BalGds", tidy=True).empty
    stored = pd.read_csv(path, dtype=str)
    assert stored.columns[-4:].tolist() == ["unit", "unit_mult", "flag", "note_ref"]


def test_update_csv_empty_fetch(bea: BEA, session: FakeSession, tmp_path: Path) -> None:
    """Nothing fetched: no file is written."""
    session.overrides["data_nipa_t10101.json"] = {"BEAAPI": {"Results": {}}}
    path = tmp_path / "none.csv"
    assert bea.update_csv(path, "NIPA", TableName="T10101", Year=2024).empty
    assert not path.exists()


def test_new_observations(bea: BEA, session: FakeSession) -> None:
    """Only rows missing from (or revised since) the earlier extract come back."""
    args: dict[str, Any] = {"TableName": "T10101", "Frequency": "A,Q", "Year": 2024}
    have = bea.get_data("NIPA", **args)
    assert bea.new_observations(have.iloc[:6], "NIPA", **args).shape[0] == 2
    revised = _load("data_nipa_t10101.json")
    revised["BEAAPI"]["Results"]["Data"][0]["DataValue"] = "(D)"
    session.overrides["data_nipa_t10101.json"] = revised
    assert len(bea.new_observations(have, "NIPA", **args)) == 1
    assert bea.new_observations(have, "NIPA", include_revisions=False, **args).empty


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_version_shows_notice(cli: core._Cli) -> None:
    """``bea version`` prints the version and BEA's notice."""
    text = cli.version()
    assert text.startswith("pybea-client ")
    assert core.NOTICE in text


def test_cli_tables(cli: core._Cli) -> None:
    """The listing commands print tables."""
    assert "GDPbyIndustry" in cli.datasets()
    assert "GeoFips" in cli.parameters("Regional")
    assert "Exports" in cli.parameter_values("IntlServTrade", "TradeDirection")
    assert "Population" in cli.parameter_values_filtered(
        "Regional", "LineCode", {"TableName": "SAINC1"}
    )


def test_cli_data_commands(cli: core._Cli, tmp_path: Path) -> None:
    """Every data command prints, or writes with --out."""
    assert "A191RL" in cli.nipa("T10101", "A,Q", 2024)
    assert "Kent" in cli.regional("CAINC1", 3, "DE", 2014, tidy=True)
    assert "TSI_ItaBalGds" in cli.ita("BalGds", "China")
    assert "Agriculture" in cli.gdp_by_industry(1, "A,Q", 2024, "11")
    assert "A191RL" in cli.get_data("NIPA", {"TableName": "T10101", "Year": 2024})
    out = tmp_path / "gdp.parquet"
    assert cli.nipa("T10101", out=str(out)).startswith("Wrote 8 rows")
    assert out.exists()
    with pytest.raises(BEAError):
        cli.iip("FinAssets")
    with pytest.raises(BEAError):
        cli.intl_serv_trade("Telecom")
    with pytest.raises(BEAError):
        cli.intl_serv_sta("Mofas")


def test_cli_update_csv(cli: core._Cli, tmp_path: Path) -> None:
    """update-csv reports the rows added."""
    path = tmp_path / "nipa.csv"
    text = cli.update_csv(str(path), "NIPA", {"TableName": "T10101"}, tidy=True)
    assert text == f"Wrote 8 new/revised rows -> {path}"


def test_cli_keeps_fips_codes_as_text(
    bea: BEA, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GeoFips codes with leading zeros reach BEA unchanged."""
    monkeypatch.setattr(core, "BEA", lambda: bea)
    core._keep_codes_as_text()
    fire.Fire(
        core._Cli,
        command=[
            "regional",
            "CAINC1",
            "3",
            "--geo-fips",
            "01000,01001",
            "--year",
            "2014",
        ],
    )
    assert session.calls[0]["GeoFips"] == "01000,01001"


def test_main_error_exits_1_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints a short message and exits 1."""
    monkeypatch.delenv("BEA_API_KEY")
    monkeypatch.setattr("sys.argv", ["bea", "datasets"])
    with pytest.raises(SystemExit) as info:
        core.main()
    assert info.value.code == 1
    assert "No BEA API key" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Live
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_smoke() -> None:
    """One small request to the real API (needs BEA_API_KEY; skipped without it)."""
    if not os.environ.get("BEA_API_KEY"):
        pytest.skip("BEA_API_KEY is not set")
    bea = BEA()
    frame = bea.nipa("T10101", frequency="A", year=2024, tidy=True)
    assert not frame.empty
    assert {"A191RL"} <= set(frame["variable"])
    assert frame["value"].notna().any()
