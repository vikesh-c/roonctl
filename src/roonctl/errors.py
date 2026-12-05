"""One error type, one exit-code table, one JSON error schema.

Every failure a caller can act on is a :class:`RoonctlError`. The CLI turns it into
``{"error": {...}}`` on stderr and the matching exit code. The table is public API: it is
listed in ``README.md`` and printed by ``roonctl commands --json``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import TypedDict


class ExitCode(IntEnum):
    """Stable process exit codes. Never renumber; add new codes at the end."""

    OK = 0
    ERROR = 1
    USAGE = 2
    CONNECT = 3
    AUTH = 4
    NOT_FOUND = 5
    AMBIGUOUS = 6
    UNSUPPORTED = 7
    TIMEOUT = 8
    REFUSED = 9
    PROTOCOL = 10


class ErrorPayload(TypedDict, total=False):
    """The documented error object; keys are stable public API."""

    code: str
    message: str
    exit_code: int
    hint: str
    details: dict[str, object]


@dataclass
class RoonctlError(Exception):
    """A failure with a stable machine code, exit code, hint and details."""

    code: str
    message: str
    exit_code: int = ExitCode.ERROR
    hint: str | None = None
    details: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__init__(self.message)

    def to_dict(self) -> ErrorPayload:
        """The documented error schema; keep keys stable."""
        payload: ErrorPayload = {
            "code": self.code,
            "message": self.message,
            "exit_code": int(self.exit_code),
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = self.details
        return payload


class UsageError(RoonctlError):
    def __init__(self, message: str, *, hint: str | None = None, code: str = "usage") -> None:
        super().__init__(code, message, ExitCode.USAGE, hint)


class ConnectError(RoonctlError):
    """The Core could not be reached, or the socket dropped."""

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        code: str = "connect_failed",
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, ExitCode.CONNECT, hint, details or {})


class AuthError(RoonctlError):
    """The Core refused the registration, or the token is missing/revoked."""

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = "run `roonctl pair` and tap Enable for the roonctl extension in Roon",
        code: str = "auth_required",
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, ExitCode.AUTH, hint, details or {})


class NotFoundError(RoonctlError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, ExitCode.NOT_FOUND, hint, details or {})


class AmbiguousError(RoonctlError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        query: str,
        candidates: list[dict[str, object]],
        hint: str | None = None,
    ) -> None:
        super().__init__(
            code,
            message,
            ExitCode.AMBIGUOUS,
            hint,
            {"query": query, "candidates": candidates},
        )


class UnsupportedError(RoonctlError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "unsupported",
        hint: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, ExitCode.UNSUPPORTED, hint, details or {})


class RoonTimeout(RoonctlError):
    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(
            "timeout",
            message,
            ExitCode.TIMEOUT,
            "raise --timeout, or check that the Roon Core is running",
            details or {},
        )


class RefusedError(RoonctlError):
    """The Core understood the request but declined it."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "refused",
        hint: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, ExitCode.REFUSED, hint, details or {})


class ProtocolError(RoonctlError):
    """The Core sent something this client cannot parse."""

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(
            "protocol_error",
            message,
            ExitCode.PROTOCOL,
            "this may be a Roon API change; run `roonctl status --verbose`",
            details or {},
        )
