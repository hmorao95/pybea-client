"""
This module reads BEA's JSON answers: rows, results and error objects (no HTTP).

Every answer is ``{"BEAAPI": {"Request": {...}, "Results": ...}}``; these
helpers find the result objects and BEA's error object, wherever it sits.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import Any  # For the decoded JSON values


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
def _records(value: object) -> list[dict[str, Any]]:
    """
    This function returns a list of row objects, whether BEA sent a list or a single object.

    Args:
        value (object): A list of dicts, a dict or nothing.

    Returns:
        list[dict[str, Any]]: The rows.
    """
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def _results(payload: object) -> list[dict[str, Any]]:
    """
    This function returns the ``Results`` objects of an answer.

    ``Results`` is usually one object; GDPbyIndustry sends a list of them.
    BEA's own client also reads rows at ``BEAAPI.Data``, beside ``Results``
    (it names the IIP dataset); without rows in ``Results``, ``BEAAPI`` then
    counts as one more result object.

    Args:
        payload (object): The decoded JSON answer.

    Returns:
        list[dict[str, Any]]: The result objects (empty if there are none).
    """
    root = payload.get("BEAAPI", {}) if isinstance(payload, dict) else {}
    if not isinstance(root, dict):
        return []
    results = _records(root.get("Results"))
    if "Data" in root and not any("Data" in result for result in results):
        results.append(root)
    return results


def _api_error(payload: object) -> tuple[str | None, str] | None:
    """
    This function finds a BEA error in an answer.

    BEA puts it under ``BEAAPI.Results.Error`` (sometimes under
    ``BEAAPI.Error``), with ``APIErrorCode``, ``APIErrorDescription`` and at
    times an ``ErrorDetail`` that says more.

    Args:
        payload (object): The decoded JSON answer.

    Returns:
        tuple[str | None, str] | None: The error code and the message, or
        ``None`` when the answer is not an error.
    """
    root = payload.get("BEAAPI", {}) if isinstance(payload, dict) else {}
    if not isinstance(root, dict):
        return None
    errors = _records(root.get("Error"))
    for result in _records(root.get("Results")):
        errors.extend(_records(result.get("Error")))
    if not errors:
        return None
    error = errors[0]
    code = error.get("APIErrorCode")
    text = str(error.get("APIErrorDescription") or "unknown error").strip()
    details = [
        str(d.get("Description")).strip()
        for d in _records(error.get("ErrorDetail"))
        if d.get("Description")
    ]
    if details:
        text = f"{text} {' '.join(details)}"
    return (None if code is None else str(code)), text
