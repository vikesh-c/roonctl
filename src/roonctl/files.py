"""Durable file writes shared by config, tokens and image output.

A writer that opens the destination directly can leave a truncated or half-written
file if the process dies mid-write. Everything roonctl owns is written to a
temporary file beside the destination and renamed over it, so a reader sees either
the old file or the complete new one.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path


def atomic_write(target: Path, payload: bytes) -> None:
    """Write ``payload`` to ``target`` atomically, creating parent directories.

    The temporary file lives in ``target.parent`` so ``os.replace`` is a rename on
    the same filesystem, and it is created owner-only (0600) like every other file
    roonctl owns.
    """
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    import tempfile

    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise
