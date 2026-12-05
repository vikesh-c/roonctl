"""Shared fixtures: a fake Core on loopback and a pairing-complete config."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from roonctl.config import CoreConfig, Settings, save
from roonctl.tokens import TokenStore

from .fake_core import TOKEN, FakeRoonCore


@pytest.fixture(autouse=True, scope="session")
def _skip_fsync() -> Iterator[None]:
    """Drop fsync durability inside tests; it is the slowest call on a WSL disk.

    Every fixture writes a config and a token through ``_atomic_write``, whose
    ``os.fsync`` costs ~45 ms here. Durability is a property of the writer, not of
    any behaviour a test asserts, so the suite does not pay for it per test.
    """
    with patch("os.fsync", lambda _fd: None):
        yield


@pytest.fixture
def core() -> Iterator[FakeRoonCore]:
    server = FakeRoonCore().start()
    try:
        yield server
    finally:
        server.stop()
        assert server.internal_errors == [], server.internal_errors
        assert server.protocol_violations == [], server.protocol_violations
        assert server.unknown_requests == [], server.unknown_requests


@pytest.fixture
def unpaired_core() -> Iterator[FakeRoonCore]:
    server = FakeRoonCore(auto_approve=False).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def config_file(tmp_path: Path, core: FakeRoonCore) -> Path:
    path = tmp_path / "config.toml"
    save(
        Settings(
            path=path,
            default_core="test",
            timeout=5.0,
            cores={"test": CoreConfig(name="test", host=core.host, port=core.port)},
        )
    )
    return path


@pytest.fixture
def paired(tmp_path: Path, config_file: Path, core: FakeRoonCore) -> dict[str, str]:
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    return {
        "ROONCTL_CONFIG": str(config_file),
        "ROONCTL_TOKENS": str(tokens.path),
    }


@pytest.fixture
def plain_env(tmp_path: Path, config_file: Path) -> dict[str, str]:
    return {
        "ROONCTL_CONFIG": str(config_file),
        "ROONCTL_TOKENS": str(tmp_path / "tokens.json"),
    }
