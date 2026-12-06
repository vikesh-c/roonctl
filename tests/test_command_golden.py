"""Every command's JSON must be byte-identical to the committed golden capture.

The typed boundary refactor changed the internals, not the contract. This test replays
every command against the fake Core and compares the exact stdout with
``tests/golden/commands.json``, normalising only values that differ on every run by
design (timestamps, the loopback port, temporary paths and the version string).

Re-capture deliberately, never to make a red test green:

    .venv/bin/python scripts/capture-golden.py
"""

from __future__ import annotations

import sys

import pytest

from .command_cases import GOLDEN_CASES
from .golden import capture, load_golden


def test_every_golden_case_is_covered() -> None:
    assert set(load_golden()) == set(GOLDEN_CASES)


@pytest.fixture(scope="module")
def captured() -> dict[str, list[str]]:
    return capture()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the capture was recorded on POSIX paths; Windows overrides are covered in test_skill_targets",
)
@pytest.mark.parametrize("command", sorted(GOLDEN_CASES))
def test_command_output_is_byte_identical_to_the_golden_capture(command: str, captured: dict[str, list[str]]) -> None:
    expected = load_golden()[command]
    actual = captured[command]
    assert actual == expected, f"{command} output changed; re-capture only if the change is intentional"
