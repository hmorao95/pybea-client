"""
Exceptions raised by :mod:`pybea`.

:class:`BEAError` is an error answer from the BEA API.
:class:`~wrapkit.http.QuotaExhausted` (from wrapkit, re-exported here) means a
per-minute byte or error limit is reached and nothing was sent.
"""

from __future__ import annotations

# Raised by wrapkit's throttle before a request that would pass a limit.
from wrapkit.http import QuotaExhausted


class BEAError(RuntimeError):
    """
    An error answer from the BEA API.

    Attributes:
        code (str | None): BEA's ``APIErrorCode``, when it sent one.
        status (int | None): The HTTP status of the answer.
    """

    def __init__(
        self, message: str, code: str | None = None, status: int | None = None
    ) -> None:
        """
        Store the message, BEA's error code and the HTTP status.

        Args:
            message (str): The message, with the key already masked.
            code (str | None): BEA's ``APIErrorCode``.
            status (int | None): The HTTP status.
        """
        super().__init__(message)
        self.code = code
        self.status = status


__all__ = ["BEAError", "QuotaExhausted"]
