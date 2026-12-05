"""Tests for the mock Core itself, so a broken fixture cannot produce false greens."""

from __future__ import annotations

from roonctl.client import probe_core
from roonctl.moo import MooConnection
from roonctl.services import REGISTRY

from .fake_core import FakeRoonCore


def test_probe_reports_core_identity(core: FakeRoonCore) -> None:
    info = probe_core(core.host, core.port)
    assert info.get("core_id") == "core-test-0001"
    assert info.get("display_name") == "Test Core"


def test_registry_register_with_token(core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    try:
        message = connection.request(
            f"{REGISTRY}/register",
            {"appinfo": {"extension_id": "com.roonctl.cli"}, "token": core.token},
            complete_on=("Registered",),
        )
    finally:
        connection.close()
    assert message.name == "Registered"
    assert message.verb == "CONTINUE"
    assert message.body["token"] == core.token


def test_registry_register_without_token_waits_then_registers(core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    try:
        message = connection.request(
            f"{REGISTRY}/register", {"appinfo": {"extension_id": "com.roonctl.cli"}}, complete_on=("Registered",)
        )
    finally:
        connection.close()
    assert message.name == "Registered"
