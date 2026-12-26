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
    if "Data" in root and not any(result.get("Data") for result in results):
        results.append(root)
    return results


def _error_text(error: dict[str, Any]) -> str:
    """
    This function returns everything an error object says.

    Args:
        error (dict[str, Any]): BEA's error object.

    Returns:
        str: The description, the details, then any other field with its
        name; empty when the object says nothing.
    """
    known = {"APIErrorCode", "APIErrorDescription", "ErrorDetail", "error", "number"}
    detail = error.get("ErrorDetail")
    details = [record.get("Description") for record in _records(detail)]
    parts = [
        error.get("APIErrorDescription"),
        error.get("error"),
        *(details if any(details) else [detail]),
        *(f"{key}: {value}" for key, value in error.items() if key not in known),
    ]
    return " ".join(str(part).strip() for part in parts if part)


def _api_error(payload: object) -> tuple[str | None, str] | None:
    """
    This function finds a BEA error in an answer.

    BEA puts it under ``BEAAPI.Results.Error`` (sometimes under
    ``BEAAPI.Error``), with ``APIErrorCode``, ``APIErrorDescription`` and at
    times an ``ErrorDetail`` that says more. BEA's own client also reads a
    list of errors, the key ``error`` and further keys; all of them reach the
    message.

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
    codes = (error.get("APIErrorCode") for error in errors)
    code = next((str(code) for code in codes if code is not None), None)
    text = "; ".join(filter(None, map(_error_text, errors)))
    return code, text or "unknown error"
