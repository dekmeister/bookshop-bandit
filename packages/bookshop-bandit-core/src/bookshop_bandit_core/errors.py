"""Errors carrying the documented CLI exit codes.

Exit codes: 0 ok, 2 usage error, 3 staged/needs input, 4 not found,
5 provider/network failure, 6 lock held. Anything unexpected exits 1.
"""

from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_STAGED = 3
EXIT_NOT_FOUND = 4
EXIT_PROVIDER = 5
EXIT_LOCKED = 6


class BookshopBanditError(Exception):
    exit_code = EXIT_ERROR
    code = "ERROR"

    def __init__(self, message: str, *, data: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.data = data or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data:
            out["data"] = self.data
        return out


class UsageError(BookshopBanditError):
    exit_code = EXIT_USAGE
    code = "USAGE"


class NeedsInput(BookshopBanditError):
    exit_code = EXIT_STAGED
    code = "NEEDS_INPUT"


class NotFound(BookshopBanditError):
    exit_code = EXIT_NOT_FOUND
    code = "NOT_FOUND"


class ProviderError(BookshopBanditError):
    exit_code = EXIT_PROVIDER
    code = "PROVIDER"


class LockHeld(BookshopBanditError):
    exit_code = EXIT_LOCKED
    code = "LOCK_HELD"


class ValidationError(UsageError):
    code = "INVALID"
