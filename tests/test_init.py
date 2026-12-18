"""This module tests :mod:`pybea` itself: constants, the BEA notice and the versions."""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For capturing the version strings
from pathlib import Path  # For the repository files

import pytest  # For approximate comparisons

import pybea  # For the version, the public names and limits
from pybea import cli as cli_module  # For the CLI facade
from pybea import client  # For the client module's limits
from tests.fakes import ROOT  # For the repository root


# --------------------------------------------------------------------------- #
# Constants and terms
# --------------------------------------------------------------------------- #
def test_limit_constants() -> None:
    """This function checks that the request limit is 100 a minute, with its source; bytes and errors too."""
    assert pybea.BEA_LIMIT is client.BEA_LIMIT is pybea.RATE_LIMIT
    assert client.BEA_LIMIT.per_minute == 100
    assert client.BEA_LIMIT.interval == pytest.approx(0.6)
    assert "bea_web_service_api_user_guide.pdf" in client.BEA_LIMIT.source
    assert "2026-12-05" in client.BEA_LIMIT.source
    assert pybea.MAX_BYTES_PER_MINUTE == 100_000_000
    assert pybea.MAX_ERRORS_PER_MINUTE == 30


def test_notice_is_verbatim_everywhere() -> None:
    """This function checks that BEA's notice is exported and shown in the README, the CLI help and docs."""
    notice = (
        "This product uses the Bureau of Economic Analysis (BEA) Data API but is "
        "not endorsed or certified by BEA."
    )
    assert notice == pybea.NOTICE
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert notice in readme
    assert notice in " ".join((cli_module._Cli.__doc__ or "").split())
    docs = " ".join((ROOT / "docs" / "index.md").read_text(encoding="utf-8").split())
    assert notice in docs


def _file_version(path: Path, pattern: str) -> str:
    """This function returns the first version captured by ``pattern`` in ``path``."""
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_pyproject_citation_and_readme_versions_agree() -> None:
    """This function checks that pyproject.toml, CITATION.cff and the README citation carry one version."""
    pyproject = _file_version(ROOT / "pyproject.toml", r'^version = "([^"]+)"')
    citation = _file_version(ROOT / "CITATION.cff", r'^version:\s*"?([^"\s]+)"?')
    readme = _file_version(ROOT / "README.md", r"\*pybea-client\* \(v([^)]+)\)")
    assert pyproject == citation == readme


def test_package_version() -> None:
    """This function checks that ``pybea.__version__`` is the version in pyproject.toml."""
    pyproject = _file_version(ROOT / "pyproject.toml", r'^version = "([^"]+)"')
    assert pybea.__version__ == pyproject


def test_public_names() -> None:
    """This function checks that every exported name is importable from the package."""
    assert sorted(pybea.__all__) == [
        "BASE_URL", "BEA", "BEAError", "BEA_LIMIT", "DATASETS",
        "MAX_BYTES_PER_MINUTE", "MAX_ERRORS_PER_MINUTE", "NOTICE",
        "QuotaExhausted", "RATE_LIMIT", "main",
    ]  # fmt: skip
    for name in pybea.__all__:
        assert hasattr(pybea, name)
