"""
This module tests :mod:`pybea.client`, on a fake session (never the network).

A fake ``requests`` session answers from the JSON files in ``tests/fixtures``
(see ``tests/fixtures/NOTICE.md``) and records each request's parameters; the
client's byte and error meter sees every attempt through ``_on_answer``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For JSON bodies of the canned answers
import logging  # For log levels and the HTTP loggers
from pathlib import Path  # For the temporary output paths
from typing import Any  # For type hints

import pandas as pd  # For reading back DataFrames and NaN checks
import pytest  # For fixtures, markers and raises
import requests  # For transport and HTTP errors
from wrapkit.http import RateLimitError  # For the error a too-fast rate raises
from wrapkit.incremental import SchemaChangeError  # For the column-change error
from wrapkit.testing import FakeResponse as WrapkitResponse  # For a caller's response
from wrapkit.testing import FakeSession as WrapkitSession  # For a caller's session

from pybea import (
    BEA,  # For the client
    BEAError,  # For the API error
    QuotaExhausted,  # For the quota error
    client,  # For the client module
    frames,  # For the frame helpers
    query,  # For the dataset names
)
from tests.fakes import (
    KEY,  # For the fake key
    FakeSession,  # For the fake session
    _Clock,  # For the fake clock
    _load,  # For loading the canned answers
    _response,  # For building responses
)


# --------------------------------------------------------------------------- #
# Key handling and redaction
# --------------------------------------------------------------------------- #
def test_missing_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that without a key, a network call fails with the sign-up link."""
    monkeypatch.delenv("BEA_API_KEY")
    with pytest.raises(ValueError, match=r"apps\.bea\.gov/API/signup"):
        BEA(session=FakeSession()).datasets()


def test_snapshot_is_replayed_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a snapshot recorded with a key is read back without one, and nothing is sent."""
    monkeypatch.setenv("WRAPKIT_SNAPSHOT_DIR", str(tmp_path))
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    recorded = BEA(session=FakeSession()).datasets()
    assert not recorded.empty

    monkeypatch.delenv("BEA_API_KEY")
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "replay")
    session = FakeSession()
    bea = BEA(session=session)
    pd.testing.assert_frame_equal(bea.datasets(), recorded)
    with pytest.raises(LookupError):  # Not recorded: refused, not asked for.
        bea.parameters("Regional")

    # A client that sends requests, or records them, still needs the key.
    for mode in ("record", "off"):
        monkeypatch.setenv("WRAPKIT_SNAPSHOT", mode)
        with pytest.raises(ValueError, match=r"^No BEA API key configured\."):
            BEA(session=session).datasets()
    assert session.calls == []


def test_key_is_sent_without_the_blanks_around_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a key read together with its line break is sent, and masked, without it."""
    session = FakeSession()
    client_ = BEA(api_key=f" {KEY}\r\n", session=session)
    client_.datasets()
    monkeypatch.setenv("BEA_API_KEY", f"{KEY}\n")
    BEA(session=session).datasets()
    assert [call["UserID"] for call in session.calls] == [KEY, KEY]
    assert client_._mask(f"{KEY} {KEY.upper()}") == "*** ***"

    # Blanks alone are no key: the environment is read, as for an empty one.
    assert "key=set" in repr(BEA(api_key=" \n"))
    monkeypatch.setenv("BEA_API_KEY", " \n")
    assert "key=missing" in repr(BEA())


def test_key_with_a_line_break_inside_stays_out_of_a_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a key read from two lines is masked where BEA's answer repeats it."""
    monkeypatch.setenv("WRAPKIT_SNAPSHOT_DIR", str(tmp_path))
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    key = f"{KEY}\nsecond-line"
    answer = _load("datasets.json")
    answer["BEAAPI"]["Request"] = {"ParameterValue": [key, key.upper()]}
    session = FakeSession()
    session.queue = [_response(json.dumps(answer))]
    BEA(api_key=key, session=session).datasets()
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"***" in stored
    assert KEY.upper().encode() not in stored.upper()
    assert b"SECOND-LINE" not in stored.upper()


def test_key_from_environment_is_sent_first(bea: BEA, session: FakeSession) -> None:
    """This function checks that the key comes from BEA_API_KEY and travels as UserID with JSON format."""
    bea.datasets()
    assert session.calls == [
        {"UserID": KEY, "method": "GetDatasetList", "ResultFormat": "JSON"}
    ]


def test_repr_hides_key() -> None:
    """This function checks that the repr says whether a key is set, never the key."""
    assert KEY not in repr(BEA())
    assert "key=set" in repr(BEA())


def test_transport_error_is_retried_and_redacted(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """This function checks that a dropped connection is retried; the last error is raised with the key masked."""
    session.queue = [
        requests.ConnectionError(f"failed for {client.BASE_URL}?UserID={KEY}")
        for _ in range(5)
    ]
    with pytest.raises(requests.ConnectionError) as info:
        bea.datasets()
    assert KEY not in str(info.value)
    assert "UserID=***" in str(info.value)
    assert len(session.calls) == 5


def test_logs_never_show_key(bea: BEA, caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that debug lines leave the key out; HTTP library lines with it are masked."""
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
    """This function checks that the echoed Request block (which repeats the key) is dropped."""
    results = bea._request("GetDatasetList")
    assert all("Request" not in r for r in results)
    assert KEY not in json.dumps(results)


# --------------------------------------------------------------------------- #
# Metadata
# --------------------------------------------------------------------------- #
def test_datasets(bea: BEA) -> None:
    """This function checks that GetDatasetList answers one row per dataset."""
    frame = bea.datasets()
    assert list(frame.columns) == ["DatasetName", "DatasetDescription"]
    assert "GDPbyIndustry" in set(frame["DatasetName"])
    assert set(frame["DatasetName"]) == set(query.DATASETS)


def test_metadata_is_memoised(bea: BEA, session: FakeSession) -> None:
    """This function checks that a metadata list is fetched once per client; callers get copies."""
    first = bea.parameters("regional")
    first.loc[0, "ParameterName"] = "changed"
    second = bea.parameters("Regional")
    assert second.loc[0, "ParameterName"] == "GeoFips"
    assert len(session.calls) == 1
    assert session.calls[0]["DatasetName"] == "Regional"


def test_parameter_values(bea: BEA, session: FakeSession) -> None:
    """This function checks that GetParameterValues answers Key and Desc rows."""
    frame = bea.parameter_values("intlservtrade", "TradeDirection")
    assert list(frame["Key"]) == ["Balance", "Exports", "Imports", "SupplementalIns"]
    assert session.calls[0]["DatasetName"] == "IntlServTrade"
    assert session.calls[0]["ParameterName"] == "TradeDirection"


def test_parameter_values_filtered(bea: BEA, session: FakeSession) -> None:
    """This function checks that filters travel as parameters."""
    frame = bea.parameter_values_filtered("Regional", "LineCode", TableName="SAINC1")
    assert list(frame["Key"]) == ["1", "2", "3"]
    assert session.calls[0]["TargetParameter"] == "LineCode"
    assert session.calls[0]["TableName"] == "SAINC1"


def test_filtered_not_supported_is_bea_error(bea: BEA) -> None:
    """This function checks that error 34 (method not implemented on the dataset) becomes BEAError."""
    with pytest.raises(BEAError, match="34") as info:
        bea.parameter_values_filtered("NIPA", "Year", TableName="T10101")
    assert info.value.code == "34"
    assert info.value.status == 200


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_regional_default_shape(bea: BEA, session: FakeSession) -> None:
    """This function checks that BEA columns are kept; date first, numbers parsed, notes attached."""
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
    """This function checks that (D), (NA) and ... become NaN with the marker kept; commas are thousands."""
    frame = bea.regional("CAINC5N", 500, geo_fips="AL", year=[2023, 2024])
    assert frame["DataValue"].iloc[0] == pytest.approx(1234.0)
    assert frame["flag"].tolist()[:4] == [pd.NA, "(D)", "(NA)", "..."]
    assert pd.isna(frame["DataValue"].iloc[1:]).all()
    assert pd.isna(frame["flag"].iloc[4])  # blank: missing, no flag
    assert frame["UNIT_MULT"].tolist() == [3] * 5
    # GeoFips codes keep their leading zeros.
    assert frame["GeoFips"].iloc[0] == "01001"


def _county(
    fips: str, value: str, note: str | None = None, year: str = "2023"
) -> dict[str, str | None]:
    """This function returns one made-up Regional row; ``NoteRef`` is left out without a note."""
    row: dict[str, str | None] = {
        "Code": "CAINC5N-500",
        "GeoFips": fips,
        "GeoName": f"County {fips}",
        "TimePeriod": year,
        "CL_UNIT": "Thousands of dollars",
        "UNIT_MULT": "3",
        "DataValue": value,
    }
    return row if note is None else row | {"NoteRef": note}


def _nipa(
    table: str, code: str, line: str, value: str, year: str = "2023"
) -> dict[str, str | None]:
    """This function returns one made-up NIPA row."""
    return {
        "TableName": table,
        "SeriesCode": code,
        "LineNumber": line,
        "LineDescription": f"Series {code}",
        "TimePeriod": year,
        "METRIC_NAME": "Current Dollars",
        "CL_UNIT": "Level",
        "UNIT_MULT": "6",
        "DataValue": value,
        "NoteRef": table,
    }


@pytest.mark.parametrize("tidy", [False, True])
def test_withheld_cells_sent_as_zero_are_missing(
    bea: BEA, session: FakeSession, *, tidy: bool
) -> None:
    """This function checks that a 0 noted (D) or (NA) is missing; a true, small (L) or footnoted 0 stays."""
    rows = [
        _county("48301", "0", "(D)"),
        _county("48303", "812,000", " "),
        _county("48305", "0", "(NA)"),
        _county("48307", "0", " "),
        _county("48309", "0", "(L)"),
        _county("48311", "(D)", "(D)"),
        _county("48313", "0", "2 (D)"),
        _county("48315", "", "(NA)"),
        _county("48317", "7", "(D)"),
        _county("48319", "0", "(L), (D)"),
        _county("48321", "0", "(2)"),
        _county("48323", "", "(L)"),
    ]
    value = "value" if tidy else "DataValue"
    expected = [None, 812000.0, None, 0.0, 0.0, None, None, None, 7.0, None, 0.0, None]
    flags = ["(D)", None, "(NA)", None, None, "(D)", "(D)", "(NA)", None]
    flags += ["(D)", None, "(L)"]
    _answer(session, *rows)
    frame = bea.regional("CAINC5N", 500, "TX", 2023, tidy=tidy)
    assert frame[value].astype(object).where(frame[value].notna(), None).tolist() == (
        expected
    )
    assert frame["flag"].astype(object).where(frame["flag"].notna(), None).tolist() == (
        flags
    )
    _answer(session, *rows)
    polars = bea.regional("CAINC5N", 500, "TX", 2023, tidy=tidy, as_polars=True)
    assert polars["flag"].to_list() == flags
    assert polars[value].fill_nan(None).to_list() == expected


def test_nipa_tidy(bea: BEA, session: FakeSession) -> None:
    """This function checks NIPA in the tidy shape: SeriesCode is the variable, frequency is derived."""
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
    """This function checks that 2024M07 parses to July; 24,563,101 to a number; UNIT_MULT is exposed."""
    frame = bea.nipa("T20600", frequency="M", year=2024)
    assert frame["date"].dt.month.tolist() == [7, 8, 9]
    assert frame["DataValue"].iloc[0] == pytest.approx(24563101.0)
    assert frame["UNIT_MULT"].iloc[0] == 6
    tidy = frames._to_tidy(frame, "NIPA")
    assert tidy["frequency"].unique().tolist() == ["M"]
    assert tidy["unit_mult"].iloc[0] == 6


def test_ita_tidy(bea: BEA) -> None:
    """This function checks ITA: TimeSeriesId is the variable, Frequency kept, Year dropped, blanks NaN."""
    frame = bea.ita("BalGds", "China", "A", [2011, 2012, 2013], tidy=True)
    assert "year" not in frame.columns
    assert frame["frequency"].unique().tolist() == ["A"]
    assert frame["variable"].unique().tolist() == ["TSI_ItaBalGds_China_A"]
    assert frame["value"].iloc[0] == pytest.approx(-295250.0)
    assert pd.isna(frame["value"].iloc[2])
    assert pd.isna(frame["flag"].iloc[2])
    assert frame["unit"].iloc[0] == "USD"


def test_gdp_by_industry_list_results(bea: BEA, session: FakeSession) -> None:
    """This function checks that GDPbyIndustry sends Results as a list and periods as Year and Quarter."""
    frame = bea.gdp_by_industry(1, ["A", "Q"], 2024, ["11", "GDP"])
    assert session.calls[0]["Industry"] == "11,GDP"
    assert frame["date"].tolist() == [
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-04-01"),
        pd.Timestamp("2024-01-01"),
    ]
    assert frame["DataValue"].iloc[3] == pytest.approx(29184.9)
    tidy = frames._to_tidy(frame, "GDPbyIndustry")
    assert "industry_description" in tidy.columns
    assert set(tidy["variable"]) == {"1"}
    assert "quarter" not in tidy.columns


def test_gdp_by_industry_error_detail(bea: BEA) -> None:
    """This function checks that an error inside a list of Results, with its ErrorDetail, is raised."""
    with pytest.raises(BEAError, match="No data exist for selected criteria"):
        bea.gdp_by_industry(1, "A", 2024, "NONE")


def test_other_helpers_send_their_parameters(bea: BEA, session: FakeSession) -> None:
    """This function checks that IIP, IntlServTrade and IntlServSTA send BEA's parameter names."""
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
    """This function checks that a helper's None parameters are not sent (BEA's defaults apply)."""
    bea.ita("BalGds")
    assert set(session.calls[0]) == {
        "UserID",
        "method",
        "ResultFormat",
        "DatasetName",
        "Indicator",
    }


def test_empty_data(bea: BEA, session: FakeSession) -> None:
    """This function checks that an answer with an empty Data list gives empty frames in both shapes."""
    session.overrides["data_nipa_t10101.json"] = {"BEAAPI": {"Results": {"Data": []}}}
    frame = bea.nipa("T10101", "A", 2024)
    assert frame.empty
    assert list(frame.columns) == ["date"]
    tidy = bea.nipa("T10101", "A", 2024, tidy=True)
    assert tidy.empty
    assert list(tidy.columns)[-4:] == ["unit", "unit_mult", "flag", "note_ref"]


def test_rows_beside_results_are_read(bea: BEA, session: FakeSession) -> None:
    """This function checks that rows sent at BEAAPI.Data, next to Results, are read (once)."""
    rows = [{"TimeSeriesId": "X", "TimePeriod": "2023", "DataValue": "-4,000"}]
    notes = [{"NoteRef": "1", "NoteText": "A note."}]
    owns: list[dict[str, Any]] = [{}, {"Data": []}, {"Data": rows}]
    for own in owns:
        results = {"Notes": notes, **own}
        body = {"BEAAPI": {"Request": {}, "Results": results, "Data": rows}}
        session.queue.append(_response(json.dumps(body)))
        frame = bea.iip("FinAssetsExclFinDeriv", "ChgPosPrice", "A")
        assert frame["DataValue"].tolist() == [-4000.0]
        assert frame.attrs["notes"] == {"1": "A note."}


@pytest.mark.parametrize(
    "root",
    [
        {"Results": {}},
        {"Results": {"Notes": []}},
        {"Datasets": [{"Datasetname": "NIPA", "APITable": []}]},
    ],
)
def test_answer_without_data_is_an_error(
    bea: BEA, session: FakeSession, tmp_path: Path, root: dict[str, Any]
) -> None:
    """This function checks that an answer without a Data list raises instead of passing for no data."""
    body = json.dumps({"BEAAPI": {"Request": {}, **root}})
    session.queue = [_response(body), _response(body)]
    with pytest.raises(BEAError, match="without a Data list"):
        bea.get_data("APIDatasetMetaData")
    with pytest.raises(BEAError, match="without a Data list"):
        bea.update_csv(tmp_path / "x.csv", "APIDatasetMetaData")


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_names_are_read_in_utf8_and_windows_1252(
    bea: BEA, session: FakeSession, encoding: str
) -> None:
    """This function checks that accented letters survive in an answer that is not UTF-8."""
    row = _county("48301", "5") | {"GeoName": "Peña\u2019s County"}
    body = {"BEAAPI": {"Results": {"Data": [row]}}}
    resp = _response(json.dumps(body, ensure_ascii=False).encode(encoding))
    resp.encoding = "utf-8"  # what requests picks for application/json
    session.queue = [resp]
    frame = bea.regional("CAINC5N", 500, "48301", 2023)
    assert frame["GeoName"].tolist() == ["Peña\u2019s County"]


def test_as_polars(bea: BEA) -> None:
    """This function checks that as_polars returns a polars frame."""
    frame = bea.nipa("T10101", "A", 2024, tidy=True, as_polars=True)
    assert type(frame).__module__.startswith("polars")
    assert frame.height == 8


def test_get_data_any_dataset(bea: BEA, session: FakeSession) -> None:
    """This function checks that get_data takes BEA's parameter names for any dataset."""
    frame = bea.get_data("nipa", TableName="T10101", Frequency="A", Year=2024)
    assert session.calls[0]["DatasetName"] == "NIPA"
    assert not frame.empty


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
def test_invalid_userid_at_http_200(bea: BEA, session: FakeSession) -> None:
    """This function checks that an error in the body of an HTTP 200 answer is raised and counted."""
    with pytest.raises(BEAError, match="Invalid API UserId") as info:
        bea.get_data("Unknown")
    assert info.value.code == "1"
    assert len(bea._meter.errors) == 1


def test_lockout_is_retried_after_retry_after(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """This function checks that a 429 (error 7) is waited out by its Retry-After, then retried."""
    session.queue = [
        _response(json.dumps(_load("error_lockout.json")), 429, {"Retry-After": "59"})
    ]
    assert not bea.datasets().empty
    assert pytest.approx(59.0) in clock.sleeps
    assert len(session.calls) == 2
    assert len(bea._meter.errors) == 1  # the 429 counted by the hook


def test_lockout_too_long_raises(bea: BEA, session: FakeSession) -> None:
    """This function checks that a Retry-After beyond 120 s is not waited out: BEAError says so."""
    session.queue = [
        _response(json.dumps(_load("error_lockout.json")), 429, {"Retry-After": "600"})
    ]
    with pytest.raises(BEAError, match="Retry-After: 600") as info:
        bea.datasets()
    assert info.value.code == "7"
    assert info.value.status == 429
    assert len(bea._meter.errors) == 1  # not counted twice


def test_lockout_without_retry_after(bea: BEA, session: FakeSession) -> None:
    """This function checks that error 7 at HTTP 200 still explains the lockout."""
    session.overrides["datasets.json"] = _load("error_lockout.json")
    with pytest.raises(BEAError, match="locks the UserID out for a while\\."):
        bea.datasets()


def test_error_directly_under_beaapi(bea: BEA, session: FakeSession) -> None:
    """This function checks that an Error object directly under BEAAPI is found too."""
    session.overrides["datasets.json"] = {
        "BEAAPI": {"Error": {"APIErrorCode": "3", "APIErrorDescription": "Bad."}}
    }
    with pytest.raises(BEAError, match="error 3"):
        bea.datasets()


def test_non_json_answer(bea: BEA, session: FakeSession) -> None:
    """This function checks that a 200 answer that is not JSON is a BEAError, with the key masked."""
    session.queue = [_response(f"<html>oops UserID={KEY}</html>")]
    with pytest.raises(BEAError, match="not JSON") as info:
        bea.datasets()
    assert KEY not in str(info.value)


def test_http_error_without_bea_error(bea: BEA, session: FakeSession) -> None:
    """This function checks that a 404 without a BEA error object raises HTTPError, key masked."""
    session.queue = [_response("not found", 404)]
    with pytest.raises(requests.HTTPError) as info:
        bea.datasets()
    assert KEY not in str(info.value)


def test_key_cut_in_two_is_masked(bea: BEA, session: FakeSession) -> None:
    """This function checks that the text quoted from an answer that is not JSON shows no part of the key."""
    session.queue = [_response("x" * 100 + KEY)]
    with pytest.raises(BEAError, match="is not JSON") as info:
        bea.datasets()
    assert "x***" in str(info.value)
    assert KEY[:8] not in str(info.value)


def test_http_error_does_not_lead_to_the_key(bea: BEA, session: FakeSession) -> None:
    """This function checks that nothing attached to the error holds the address with the key."""
    answer = _response("not found", 404)
    answer.url = f"https://apps.bea.gov/api/data?UserID={KEY}"
    session.queue = [answer]
    with pytest.raises(requests.HTTPError, match=r"UserID=\*\*\*") as info:
        bea.datasets()
    error = info.value
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.request is None
    assert error.response is None


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #
def test_requests_are_spaced_to_the_limit(bea: BEA, clock: _Clock) -> None:
    """This function checks that two requests leave 0.6 s apart (100 a minute)."""
    bea.datasets()
    bea.parameters("Regional")
    assert clock.sleeps == [pytest.approx(0.6)]


def test_faster_rate_is_refused() -> None:
    """This function checks that a rate above 100 a minute raises RateLimitError; a slower one is fine."""
    with pytest.raises(RateLimitError):
        BEA(requests_per_second=2.0)
    assert BEA(requests_per_second=1.0)._throttle.interval == pytest.approx(1.0)


def test_errors_limit_stops_before_sending(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """This function checks that after 30 errors in a minute no request is sent; the window then frees up."""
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
    """This function checks that after 100 MB in a minute no request is sent; the window then frees up."""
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
    """This function checks that every answer's body counts towards the byte limit."""
    bea.datasets()
    size = len(json.dumps(_load("datasets.json")).encode())
    assert sum(n for _, n in bea._meter.received) == size


def test_meter_is_shared_by_clients(session: FakeSession) -> None:
    """This function checks that two clients draw on one meter, as BEA counts per UserID."""
    first, second = BEA(session=session), BEA(session=session)
    assert first._meter is second._meter


def test_error_limit_applies_to_retries(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """This function checks that retries check the limits too: a 503 storm stops once 30 errors are counted."""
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
    """This function checks that each writer fetches and writes its format."""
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
    """This function checks that first run writes all, a second adds nothing, a revision is upserted."""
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
    """This function checks that the tidy shape keys on dimensions, variable and date."""
    path = tmp_path / "ita.csv"
    assert len(bea.update_csv(path, "ITA", Indicator="BalGds", tidy=True)) == 3
    assert bea.update_csv(path, "ITA", Indicator="BalGds", tidy=True).empty
    stored = pd.read_csv(path, dtype=str)
    assert stored.columns[-4:].tolist() == ["unit", "unit_mult", "flag", "note_ref"]


def test_update_csv_refuses_other_shape(bea: BEA, tmp_path: Path) -> None:
    """This function checks that a stored file of the other shape raises and is left as it is."""
    path = tmp_path / "ita.csv"
    bea.update_csv(path, "ITA", Indicator="BalGds", tidy=True)
    written = path.read_bytes()
    assert b"\r\n" not in written
    with pytest.raises(SchemaChangeError):
        bea.update_csv(path, "ITA", Indicator="BalGds")
    assert path.read_bytes() == written


def test_update_csv_empty_fetch(bea: BEA, session: FakeSession, tmp_path: Path) -> None:
    """This function checks that when nothing is fetched, no file is written."""
    session.overrides["data_nipa_t10101.json"] = {"BEAAPI": {"Results": {"Data": []}}}
    path = tmp_path / "none.csv"
    assert bea.update_csv(path, "NIPA", TableName="T10101", Year=2024).empty
    assert not path.exists()
    path.write_text("a,b\n1,2\n", encoding="utf-8")
    assert bea.update_csv(path, "NIPA", TableName="T10101", Year=2024).empty
    assert path.read_text(encoding="utf-8") == "a,b\n1,2\n"


def test_new_observations(bea: BEA, session: FakeSession) -> None:
    """This function checks that only rows missing from (or revised since) the earlier extract come back."""
    args: dict[str, Any] = {"TableName": "T10101", "Frequency": "A,Q", "Year": 2024}
    have = bea.get_data("NIPA", **args)
    assert bea.new_observations(have.iloc[:6], "NIPA", **args).shape[0] == 2
    revised = _load("data_nipa_t10101.json")
    revised["BEAAPI"]["Results"]["Data"][0]["DataValue"] = "(D)"
    session.overrides["data_nipa_t10101.json"] = revised
    assert len(bea.new_observations(have, "NIPA", **args)) == 1
    assert bea.new_observations(have, "NIPA", include_revisions=False, **args).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_new_observations_from_an_empty_frame(bea: BEA, *, tidy: bool) -> None:
    """This function checks that against a frame without rows or columns everything is new."""
    args: dict[str, Any] = {"TableName": "T10101", "Year": 2024, "tidy": tidy}
    fetched = bea.get_data("NIPA", **args)
    assert len(bea.new_observations(pd.DataFrame(), "NIPA", **args)) == len(fetched)


@pytest.mark.parametrize("name", ["x.xlsx", "x.parquet", "x.json"])
def test_update_csv_refuses_other_formats(
    bea: BEA, session: FakeSession, tmp_path: Path, name: str
) -> None:
    """This function checks that a stored file that is not a CSV raises before the request."""
    path = tmp_path / name
    path.write_bytes(b"\x9b not a CSV")
    with pytest.raises(ValueError, match="updates CSV files"):
        bea.update_csv(path, "NIPA", TableName="T10101", Year=2024)
    assert not session.calls
    assert path.read_bytes() == b"\x9b not a CSV"


def _mne(value: str, **over: str | None) -> dict[str, str | None]:
    """This function returns one made-up MNE row, with the columns BEA's beaapi pages show."""
    row: dict[str, str | None] = {
        "Year": "2012",
        "SeriesID": "8",
        "SeriesName": "Employment",
        "Row": "Canada",
        "ColumnGParent": None,
        "ColumnParent": None,
        "Column": "All Industries Total",
        "RowCode": "100",
        "ColumnCode": "0000",
        "ColumnParentCode": "0",
        "ColumnGParentCode": "0",
        "TableScale": "Thousands of Employees",
        "DataValueUnformatted": value.replace(",", ""),
        "TableColumnDisplayOrder": "1.00",
        "TableRowDisplayOrder": "15.50",
        "DataValue": value,
    }
    return row | over


def _answer(session: FakeSession, *rows: dict[str, str | None]) -> None:
    """This function queues a GetData answer with the given rows."""
    body = {"BEAAPI": {"Request": {}, "Results": {"Data": list(rows), "Notes": []}}}
    session.queue.append(_response(json.dumps(body)))


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_overwrites_a_revised_mne_value(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a revised or moved MNE cell stays one row in both shapes."""
    path = tmp_path / "mne.csv"
    column = "value" if tidy else "DataValue"
    _answer(session, _mne("5,560.8"), _mne("9", Year="2013"))
    assert len(bea.update_csv(path, "MNE", tidy=tidy)) == 2
    _answer(session, _mne("5,563.1"), _mne("9", Year="2013"))
    assert bea.update_csv(path, "MNE", tidy=tidy)[column].tolist() == [5563.1]
    assert pd.read_csv(path)[column].tolist() == [5563.1, 9.0]
    moved = {"TableRowDisplayOrder": "16.00", "TableColumnDisplayOrder": "2.00"}
    _answer(session, _mne("5,563.1", **moved), _mne("9", Year="2013", **moved))
    assert bea.update_csv(path, "MNE", tidy=tidy).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_new_observations_mne(bea: BEA, session: FakeSession, *, tidy: bool) -> None:
    """This function checks that a revised MNE value is a revision, also against numbers read by pandas."""
    _answer(session, _mne("560.8"), _mne("9", Year="2013"))
    have = bea.get_data("MNE", tidy=tidy)
    repeat = "data_value_unformatted" if tidy else "DataValueUnformatted"
    as_numbers = have.assign(**{repeat: pd.to_numeric(have[repeat])})
    for existing in (have, as_numbers):
        _answer(session, _mne("560.8"), _mne("9", Year="2013"))
        assert bea.new_observations(existing, "MNE", tidy=tidy).empty
        _answer(session, _mne("563.1"), _mne("9", Year="2013"))
        assert len(bea.new_observations(existing, "MNE", tidy=tidy)) == 1
        _answer(session, _mne("563.1"), _mne("9", Year="2013"))
        assert bea.new_observations(
            existing, "MNE", tidy=tidy, include_revisions=False
        ).empty


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize("current", ["560.8", "563.1", "570"])
def test_update_csv_cleans_repeated_mne_rows(
    bea: BEA, session: FakeSession, tmp_path: Path, current: str, *, tidy: bool
) -> None:
    """This function checks that a file with old and revised rows keeps only the fetched value."""
    path = tmp_path / "mne.csv"
    column = "value" if tidy else "DataValue"
    _answer(session, _mne("560.8"), _mne("563.1"), _mne("9", Year="2013"))
    bea.get_data("MNE", tidy=tidy).to_csv(path, index=False)
    assert len(pd.read_csv(path)) == 3
    _answer(session, _mne(current))
    bea.update_csv(path, "MNE", tidy=tidy)
    assert pd.read_csv(path)[column].tolist() == [float(current), 9.0]
    _answer(session, _mne(current))
    assert bea.update_csv(path, "MNE", tidy=tidy).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_refuses_repeats_it_cannot_settle(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that repeated rows outside the request raise and leave the file alone."""
    path = tmp_path / "mne.csv"
    _answer(session, _mne("560.8"), _mne("563.1"))
    bea.get_data("MNE", tidy=tidy).to_csv(path, index=False)
    written = path.read_bytes()
    _answer(session, _mne("9", Year="2013"))
    with pytest.raises(ValueError, match="does not cover") as error:
        bea.update_csv(path, "MNE", tidy=tidy)
    assert "Canada" in str(error.value)
    assert path.read_bytes() == written


def test_update_csv_mne_file_with_the_old_column_order(
    bea: BEA, session: FakeSession, tmp_path: Path
) -> None:
    """This function checks that a tidy file whose value sits among the dimensions still updates."""
    path = tmp_path / "mne.csv"
    _answer(session, _mne("560.8"), _mne("9", Year="2013"))
    tidy = bea.get_data("MNE", tidy=True)
    moved = ["data_value_unformatted", "date"]
    old = tidy[[*moved, *(c for c in tidy.columns if c not in moved)]]
    old.to_csv(path, index=False)
    _answer(session, _mne("563.1"))
    assert len(bea.update_csv(path, "MNE", tidy=True)) == 1
    stored = pd.read_csv(path)
    assert stored.columns.tolist() == old.columns.tolist()
    assert stored["value"].tolist() == [563.1, 9.0]
    assert stored["data_value_unformatted"].tolist() == [563.1, 9.0]


def test_update_csv_mne_other_shape(
    bea: BEA, session: FakeSession, tmp_path: Path
) -> None:
    """This function checks that a stored MNE file of the other shape still raises."""
    path = tmp_path / "mne.csv"
    _answer(session, _mne("560.8"))
    bea.update_csv(path, "MNE", tidy=True)
    _answer(session, _mne("560.8"))
    with pytest.raises(SchemaChangeError):
        bea.update_csv(path, "MNE")


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_keeps_rows_only_the_layout_tells_apart(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that no fetched row is lost when only the display order differs."""
    path = tmp_path / "mne.csv"
    rows = [_mne("1"), _mne("2", TableRowDisplayOrder="20.00")]
    _answer(session, *rows)
    bea.update_csv(path, "MNE", tidy=tidy)
    assert len(pd.read_csv(path)) == 2
    _answer(session, *rows)
    assert bea.update_csv(path, "MNE", tidy=tidy).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_repairs_withheld_cells_stored_as_zero(
    bea: BEA,
    session: FakeSession,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that zeros 0.3.0 stored for withheld cells go, also outside the request."""
    path = tmp_path / "county.csv"
    value = "value" if tidy else "DataValue"
    args: dict[str, Any] = {"TableName": "CAINC5N", "LineCode": 500, "tidy": tidy}
    rows = [
        _county("48301", "0", "(D)", "2019"),
        _county("48301", "0", "(D)", "2023"),
        _county("48307", "0", " ", "2019"),
        _county("48309", "0", "(L)", "2019"),
    ]
    _answer(session, *rows)
    old = bea.get_data("Regional", **args)
    old[value] = 0.0
    old["flag"] = pd.NA
    old.to_csv(path, index=False)
    _answer(session, rows[1])
    with caplog.at_level(logging.WARNING, logger="pybea"):
        changed = bea.update_csv(path, "Regional", Year=2023, **args)
    assert changed["flag"].tolist() == ["(D)"]
    assert "1 value(s) that BEA withholds" in caplog.text
    stored = pd.read_csv(path)
    hidden = stored["flag"].eq("(D)")
    assert hidden.sum() == 2
    assert stored.loc[hidden, value].isna().all()
    assert stored.loc[~hidden, value].tolist() == [0.0, 0.0]
    written = path.read_bytes()
    _answer(session, rows[1])
    assert bea.update_csv(path, "Regional", Year=2023, **args).empty
    assert path.read_bytes() == written


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_keeps_a_line_that_two_tables_share(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a series on the same line of two tables stays in both."""
    path = tmp_path / "nipa.csv"
    table = "table_name" if tidy else "TableName"
    first = [_nipa("T10105", "GDP", "1", "100"), _nipa("T10105", "PCE", "2", "60")]
    second = [_nipa("T10705", "GDP", "1", "100"), _nipa("T10705", "GNP", "4", "101")]
    for rows in (first, second, first):
        _answer(session, *rows)
        bea.update_csv(path, "NIPA", tidy=tidy)
    assert pd.read_csv(path)[table].tolist() == ["T10105"] * 2 + ["T10705"] * 2
    # 0.3.0 left the shared line under the table updated last: the next update
    # of the other table brings it back.
    damaged = pd.read_csv(path, dtype=str).iloc[1:]
    damaged.to_csv(path, index=False)
    _answer(session, *first)
    assert len(bea.update_csv(path, "NIPA", tidy=tidy)) == 1
    assert len(pd.read_csv(path)) == 4


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_follows_a_series_to_its_new_line(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that series whose line moved, one of them on two lines, are not stored twice."""
    path = tmp_path / "nipa.csv"
    line, series, value = (
        ("line_number", "variable", "value")
        if tidy
        else ("LineNumber", "SeriesCode", "DataValue")
    )
    _answer(
        session,
        _nipa("T50405", "HEALTH", "5", "49", "2022"),
        _nipa("T50405", "HEALTH", "5", "50"),
        _nipa("T50405", "SHOPS", "9", "20"),
        _nipa("T50405", "SHOPS", "14", "20"),
        _nipa("T50405", "GONE", "15", "3"),
    )
    bea.update_csv(path, "NIPA", tidy=tidy)
    after = [
        _nipa("T50405", "CENTERS", "5", "30"),
        _nipa("T50405", "HEALTH", "7", "50"),
        _nipa("T50405", "SHOPS", "9", "21"),
        _nipa("T50405", "SHOPS", "16", "21"),
    ]
    _answer(session, *after)
    changed = bea.update_csv(path, "NIPA", tidy=tidy)
    assert sorted(changed[series]) == ["CENTERS", "SHOPS", "SHOPS"]
    stored = pd.read_csv(path)[[series, line, value]]
    assert sorted(map(tuple, stored.to_numpy().tolist())) == [
        ("CENTERS", 5, 30.0),
        ("GONE", 15, 3.0),  # no longer in the table: kept
        ("HEALTH", 5, 49.0),  # 2022, not fetched
        ("HEALTH", 7, 50.0),
        ("SHOPS", 9, 21.0),
        ("SHOPS", 16, 21.0),
    ]
    written = path.read_bytes()
    _answer(session, *after)
    assert bea.update_csv(path, "NIPA", tidy=tidy).empty
    assert path.read_bytes() == written


@pytest.mark.parametrize("tidy", [False, True])
def test_moved_line_stored_twice_is_cleaned(
    bea: BEA,
    session: FakeSession,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that only the fetched line of a series stays, and that a warning says so."""
    path = tmp_path / "nipa.csv"
    _answer(
        session,
        _nipa("T50405", "HEALTH", "5", "50"),
        _nipa("T50405", "HEALTH", "7", "52"),
    )
    bea.get_data("NIPA", tidy=tidy).to_csv(path, index=False)
    _answer(session, _nipa("T50405", "HEALTH", "7", "52"))
    with caplog.at_level(logging.WARNING, logger="pybea"):
        assert bea.update_csv(path, "NIPA", tidy=tidy).empty
    assert f"{path}: removing 1 stored row(s)" in caplog.text
    assert "T50405, 5, A, HEALTH" in caplog.text or "HEALTH, 5, 2023" in caplog.text
    stored = pd.read_csv(path)
    assert stored["line_number" if tidy else "LineNumber"].tolist() == [7]
    assert stored["value" if tidy else "DataValue"].tolist() == [52.0]


@pytest.mark.parametrize("tidy", [False, True])
def test_new_observations_of_a_moved_line(
    bea: BEA, session: FakeSession, *, tidy: bool
) -> None:
    """This function checks that a moved line is not a new row, and is a revision only with a new value."""
    _answer(session, _nipa("T50405", "HEALTH", "5", "50"))
    have = bea.get_data("NIPA", tidy=tidy)
    _answer(session, _nipa("T50405", "HEALTH", "7", "50"))
    assert bea.new_observations(have, "NIPA", tidy=tidy).empty
    _answer(session, _nipa("T50405", "HEALTH", "7", "52"))
    assert len(bea.new_observations(have, "NIPA", tidy=tidy)) == 1
    _answer(session, _nipa("T50405", "HEALTH", "7", "52"))
    assert bea.new_observations(have, "NIPA", tidy=tidy, include_revisions=False).empty


@pytest.mark.parametrize("notes", [(None, "*"), ("*", None), (None, None)])
def test_update_csv_when_a_note_appears_or_disappears(
    bea: BEA, session: FakeSession, tmp_path: Path, notes: tuple[str | None, str | None]
) -> None:
    """This function checks that rows with and without a note go into one file."""
    path = tmp_path / "county.csv"
    for year, note in zip(("2023", "2024"), notes, strict=True):
        _answer(session, _county("48301", "5", note, year))
        assert len(bea.update_csv(path, "Regional", Year=year)) == 1
    stored = pd.read_csv(path)
    assert stored["TimePeriod"].tolist() == [2023, 2024]
    assert stored["NoteRef"].fillna("").tolist() == [note or "" for note in notes]


def test_update_csv_file_without_a_note_column(
    bea: BEA, session: FakeSession, tmp_path: Path
) -> None:
    """This function checks that a file 0.3.0 wrote without NoteRef gets an empty one."""
    path = tmp_path / "county.csv"
    _answer(session, _county("48301", "5"))
    old = bea.regional("CAINC5N", 500, "48301", 2023)
    old.drop(columns="NoteRef", errors="ignore").to_csv(path, index=False)
    _answer(session, _county("48301", "0", "(D)", "2024"))
    assert len(bea.update_csv(path, "Regional", Year=2024)) == 1
    stored = pd.read_csv(path)
    assert stored["NoteRef"].fillna("").tolist() == ["", "(D)"]


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_keeps_mne_selections_apart(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that two directions, or two ownership levels, are different rows of one file."""
    path = tmp_path / "mne.csv"
    value = "value" if tidy else "DataValue"
    selections: list[tuple[str, dict[str, Any]]] = [
        ("5", {"DirectionOfInvestment": "Inward", "OwnershipLevel": 0}),
        ("7", {"DirectionOfInvestment": "Outward", "OwnershipLevel": 0}),
        ("9", {"DirectionOfInvestment": "Outward", "OwnershipLevel": 1}),
        ("6", {"directionofinvestment": "inward", "ownershiplevel": "0"}),
    ]
    for number, selection in selections:
        _answer(session, _mne(number))
        bea.update_csv(path, "MNE", tidy=tidy, **selection)
    stored = pd.read_csv(path)
    direction, level = (
        ("direction_of_investment", "ownership_level")
        if tidy
        else ("DirectionOfInvestment", "OwnershipLevel")
    )
    assert stored[[direction, level, value]].to_numpy().tolist() == [
        ["inward", 0, 6.0],
        ["outward", 0, 7.0],
        ["outward", 1, 9.0],
    ]


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_mne_file_without_the_selection(
    bea: BEA,
    session: FakeSession,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that a file of 0.3.0, which names no selection, updates with a warning."""
    path = tmp_path / "mne.csv"
    _answer(session, _mne("5"))
    frame = bea.get_data("MNE", tidy=tidy)
    added = [
        "DirectionOfInvestment",
        "Classification",
        "OwnershipLevel",
        "NonbankAffiliatesOnly",
        "direction_of_investment",
        "classification",
        "ownership_level",
        "nonbank_affiliates_only",
        "NoteRef",
    ]
    old = frame.drop(columns=[c for c in added if c in frame.columns])
    old.to_csv(path, index=False)
    _answer(session, _mne("6"), _mne("7", Year="2013"))
    with caplog.at_level(logging.WARNING, logger="pybea"):
        changed = bea.update_csv(path, "MNE", tidy=tidy, DirectionOfInvestment="Inward")
    assert len(changed) == 2
    assert "does not say which" in caplog.text
    stored = pd.read_csv(path)
    assert stored["value" if tidy else "DataValue"].tolist() == [6.0, 7.0]
    assert not {"DirectionOfInvestment", "direction_of_investment"} & set(stored)
    _answer(session, _mne("6"), _mne("8", Year="2013"))
    new = bea.new_observations(path, "MNE", tidy=tidy, DirectionOfInvestment="Inward")
    assert len(new) == 1


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_restores_a_misread_name(
    bea: BEA, session: FakeSession, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a name 0.3.0 misread, which is part of the key, does not add a row."""
    path = tmp_path / "mne.csv"
    column = "row" if tidy else "Row"
    _answer(session, _mne("5", Row="Peña"), _mne("9", Row="Peru", RowCode="101"))
    old = bea.get_data("MNE", tidy=tidy)
    old[column] = old[column].str.replace("ñ", "\ufffd")
    old.to_csv(path, index=False)
    _answer(session, _mne("5", Row="Peña"))
    assert bea.new_observations(path, "MNE", tidy=tidy).empty
    _answer(session, _mne("6", Row="Peña"))
    assert len(bea.update_csv(path, "MNE", tidy=tidy)) == 1
    stored = pd.read_csv(path)
    assert stored[column].tolist() == ["Peru", "Peña"]
    assert stored["value" if tidy else "DataValue"].tolist() == [9.0, 6.0]


# --------------------------------------------------------------------------- #
# Session, User-Agent and the wrapkit hooks
# --------------------------------------------------------------------------- #
def test_empty_key_reads_the_environment() -> None:
    """This function checks that ``api_key=""`` falls back to ``BEA_API_KEY``, as ``None`` does."""
    assert "key=set" in repr(BEA(api_key=""))


def test_repr_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the repr reads ``BEA(key=missing, timeout=...)`` without a key."""
    monkeypatch.delenv("BEA_API_KEY")
    assert repr(BEA(timeout=30.0)) == "BEA(key=missing, timeout=30.0)"


def test_built_session_names_the_package() -> None:
    """This function checks that a session the client creates carries the package's User-Agent."""
    agent = BEA().session.headers["User-Agent"]
    assert agent == client._USER_AGENT
    assert "pybea-client/0.1" in client._USER_AGENT


def test_a_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's session with its own User-Agent is left alone."""
    session = WrapkitSession(WrapkitResponse(json=_load("datasets.json")))
    session.headers["User-Agent"] = "caller-agent/1.0"
    BEA(session=session).datasets()
    sent = session.calls[0][2].get("headers") or {}
    assert "User-Agent" not in sent
    assert session.headers["User-Agent"] == "caller-agent/1.0"


def test_request_line_leaves_out_the_key(
    bea: BEA, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that the DEBUG request line names the endpoint and its parameters, not the key."""
    caplog.set_level(logging.DEBUG, logger="pybea")
    bea.datasets()
    lines = [r.getMessage() for r in caplog.records if r.name == "pybea"]
    assert lines[0] == (
        f"GET {client.BASE_URL} method=GetDatasetList&ResultFormat=JSON"
    )


def test_retried_answers_count_their_bytes(
    bea: BEA, session: FakeSession, clock: _Clock
) -> None:
    """This function checks that every attempt's body counts towards the byte limit, retries included."""
    session.queue = [_response("busy!", 503)]
    bea.datasets()
    size = len(json.dumps(_load("datasets.json")).encode())
    assert sorted(n for _, n in bea._meter.received) == [5, size]
    assert len(bea._meter.errors) == 1
