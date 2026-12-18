"""This module tests :mod:`pybea.cli`: the Fire commands and the entry point."""

from __future__ import annotations  # For postponed evaluation of annotations

import sys  # For the standard streams
from pathlib import Path  # For the temporary output paths

import fire  # For driving the CLI facade
import pytest  # For monkeypatching, output capture and raises

from pybea import BEA, BEAError, client  # For the client, its error and module
from pybea import cli as cli_module  # For the CLI facade and entry points
from tests.fakes import FakeSession  # For the fake session


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_version_shows_notice(cli: cli_module._Cli) -> None:
    """This function checks that ``bea version`` prints the version and BEA's notice."""
    text = cli.version()
    assert text.startswith("pybea-client ")
    assert client.NOTICE in text


def test_cli_tables(cli: cli_module._Cli) -> None:
    """This function checks that the listing commands print tables."""
    assert "GDPbyIndustry" in cli.datasets()
    assert "GeoFips" in cli.parameters("Regional")
    assert "Exports" in cli.parameter_values("IntlServTrade", "TradeDirection")
    assert "Population" in cli.parameter_values_filtered(
        "Regional", "LineCode", {"TableName": "SAINC1"}
    )


def test_cli_data_commands(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that every data command prints, or writes with --out."""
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


def test_cli_update_csv(cli: cli_module._Cli, tmp_path: Path) -> None:
    """This function checks that update-csv reports the rows added."""
    path = tmp_path / "nipa.csv"
    text = cli.update_csv(str(path), "NIPA", {"TableName": "T10101"}, tidy=True)
    assert text == f"Wrote 8 new/revised rows -> {path}"


def test_cli_keeps_fips_codes_as_text(
    bea: BEA, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that GeoFips codes with leading zeros reach BEA unchanged."""
    monkeypatch.setattr(cli_module, "BEA", lambda: bea)
    cli_module._keep_codes_as_text()
    fire.Fire(
        cli_module._Cli,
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
    """This function checks that an expected error prints a short message and exits 1."""
    monkeypatch.delenv("BEA_API_KEY")
    monkeypatch.setattr("sys.argv", ["bea", "datasets"])
    with pytest.raises(SystemExit) as info:
        cli_module.main()
    assert info.value.code == 1
    assert "No BEA API key" in capsys.readouterr().err


def test_cli_entry_point_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that ``cli()`` sets UTF-8 pipes, runs ``main()`` and returns None (exit 0)."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "_utf8_pipes", lambda: calls.append("pipes"))
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    assert cli_module.cli() is None  # type: ignore[func-returns-value]
    assert calls == ["pipes", "main"]


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """This class is a stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("pybea.cli.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    cli_module._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"
