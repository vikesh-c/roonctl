"""Per-Core pairing tokens, in a separate owner-only file.

Roon returns one bearer token per Core after the user taps Enable. A token grants
control of every zone and read access to the whole library, so it is treated like a
password: 0600, never printed, never included in errors or logs.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from pathlib import Path
from typing import Required, TypedDict

from .config import _atomic_write
from .errors import UsageError

IS_WINDOWS = os.name == "nt"


class TokenAudit(TypedDict, total=False):
    """What ``status`` reports about the token file; never a token value."""

    path: Required[str]
    exists: Required[bool]
    secure: Required[bool]
    mode: str | None
    repaired: bool


class TokenStore:
    """A JSON map of ``core_id -> token`` with owner-only permissions."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise UsageError(
                f"cannot read the token file {self.path}: {exc}",
                hint="delete it and run `roonctl pair` again",
                code="token_file_invalid",
            ) from exc
        tokens = payload.get("tokens") if isinstance(payload, dict) else None
        if not isinstance(tokens, dict):
            raise UsageError(
                f"token file {self.path} has no 'tokens' object",
                hint="delete it and run `roonctl pair` again",
                code="token_file_invalid",
            )
        return {key: value for key, value in tokens.items() if isinstance(key, str) and isinstance(value, str)}

    def get(self, core_id: str) -> str | None:
        return self._read().get(core_id)

    def ids(self) -> list[str]:
        return sorted(self._read())

    def set(self, core_id: str, token: str) -> None:
        tokens = self._read()
        tokens[core_id] = token
        payload = json.dumps({"version": 1, "tokens": tokens}, indent=2, sort_keys=True) + "\n"
        _atomic_write(self.path, payload.encode("utf-8"), mode=0o600)

    def remove(self, core_id: str) -> bool:
        tokens = self._read()
        if core_id not in tokens:
            return False
        del tokens[core_id]
        payload = json.dumps({"version": 1, "tokens": tokens}, indent=2, sort_keys=True) + "\n"
        _atomic_write(self.path, payload.encode("utf-8"), mode=0o600)
        return True

    def audit(self) -> TokenAudit:
        """Report whether the token file exists and is private. Never returns a token.

        On Windows, mode bits do not describe access: ``os.chmod`` only toggles the
        read-only attribute. The file inherits the ACL of the per-user profile
        directory (user, SYSTEM and Administrators only), so it is reported as
        secure with ``mode`` null rather than a misleading 0666.
        """
        if not self.path.exists():
            return TokenAudit(path=str(self.path), exists=False, mode=None, secure=True)
        if IS_WINDOWS:
            return TokenAudit(path=str(self.path), exists=True, mode=None, secure=True)
        mode = stat.S_IMODE(self.path.stat().st_mode)
        secure = mode & 0o077 == 0
        repaired = False
        if not secure:
            # Repair a loose file rather than refusing to run; report what we found.
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)
                mode = stat.S_IMODE(self.path.stat().st_mode)
                secure = mode & 0o077 == 0
                repaired = True
        return TokenAudit(
            path=str(self.path),
            exists=True,
            mode=f"{mode:04o}",
            secure=secure,
            repaired=repaired,
        )
