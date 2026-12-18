"""Run every command against the fake Core and normalise what is volatile.

A golden capture proves the refactor did not change any command's JSON: the same
inputs against the same fake Core must produce the same bytes, except for the values
that are different on every run by design (timestamps, ports, temp paths, measured
durations and the version under test).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from roonctl import discovery as discovery_module
from roonctl.discovery import Discovery
from roonctl.skilltargets import PLATFORMS
from roonctl.sood import CoreAnnouncement

from .command_cases import GOLDEN_CASES, case_world
from .fake_core import TOKEN, FakeRoonCore
from .helpers import run_cli

ROOT = Path(__file__).resolve().parents[1]
# A developer machine has some of these set; the golden must not depend on them.
ISOLATED_ENV = {name for platform in PLATFORMS for name in platform.env_vars}
DISCOVERY_REPORT = Discovery(
    cores=[
        CoreAnnouncement(
            host="10.0.0.5",
            port=9330,
            display_name="Core",
            display_version="2.75",
            http_port=9100,
        )
    ],
    sources={"10.0.0.5:9330": ["multicast/broadcast"]},
    interfaces=[],
    tailscale_peers=[],
    duration_ms=5,
    hosts_scanned=0,
)


def _environment(core: FakeRoonCore, base: Path) -> dict[str, str]:
    """A paired config, an empty HOME and an empty PATH for one command case.

    ``skill targets`` reports whether an agent is installed, and detection looks at
    ``$HOME`` and ``PATH``. Both must be empty here or the capture records whichever
    agent binaries the machine running the gate happens to have.
    """
    home = base / "home"
    home.mkdir()
    path = base / "bin"
    path.mkdir()
    config = base / "config.toml"
    config.write_text(
        "\n".join(
            [
                'default_core = "test"',
                "timeout = 5.0",
                "",
                "[core.test]",
                'host = "127.0.0.1"',
                f"port = {core.port}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    tokens = base / "tokens.json"
    tokens.write_text(json.dumps({"version": 1, "tokens": {"core-test-0001": TOKEN}}), encoding="utf-8")
    os.chmod(tokens, 0o600)
    return {
        "ROONCTL_CONFIG": str(config),
        "ROONCTL_TOKENS": str(tokens),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "PATH": str(path),
    }


@contextmanager
def fake_core() -> Iterator[FakeRoonCore]:
    core = FakeRoonCore().start()
    try:
        yield core
    finally:
        core.stop()
        assert core.internal_errors == [], core.internal_errors
        assert core.protocol_violations == [], core.protocol_violations
        assert core.unknown_requests == [], core.unknown_requests


def normalise(text: str, *, root: Path, home: Path, tmp: Path, port: int) -> str:
    replacements = [
        (str(tmp), "{tmp}"),
        (str(home), "{home}"),
        (str(root), "{root}"),
        (f"127.0.0.1:{port}", "{host}:{port}"),
        (re.escape(f'"port": {port}'), '"port": "{port}"'),
        (re.escape(f"port = {port}"), "port = {port}"),
        (r'"ts": "[^"]+"', '"ts": "{ts}"'),
        (r'"latency_ms": \d+', '"latency_ms": "{n}"'),
        (r'"duration_ms": \d+', '"duration_ms": "{n}"'),
        (r'("(?:client_)?version": )"\d+\.\d+\.\d+"', r'\1"{version}"'),
        (r"version: \d+\.\d+\.\d+", "version: {version}"),
        (r"roonctl \d+\.\d+\.\d+", "roonctl {version}"),
        (r"<!-- roonctl-skill-version: \S+ -->", "<!-- roonctl-skill-version: {version} -->"),
    ]
    for pattern, replacement in replacements:
        text = re.sub(pattern, replacement, text)
    return text


def capture() -> dict[str, list[str]]:
    """Run every golden case and return the normalised stdout of every step."""
    captured: dict[str, list[str]] = {}
    saved = os.environ.copy()
    for name in ISOLATED_ENV:
        os.environ.pop(name, None)
    try:
        with fake_core() as core:
            for command, steps in GOLDEN_CASES.items():
                with tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    tmp = base / "files"
                    tmp.mkdir()
                    env = _environment(core, base)
                    outputs: list[str] = []
                    with (
                        patch.object(discovery_module, "probe", lambda _wait, **_kwargs: DISCOVERY_REPORT),
                        case_world(command, core),
                    ):
                        for step in steps:
                            args = [part.replace("{tmp}", str(tmp)) for part in step]
                            code, out, err = run_cli(args, env)
                            assert code == 0, f"{command}: {err}"
                            outputs.append(normalise(out, root=ROOT, home=Path(env["HOME"]), tmp=base, port=core.port))
                    captured[command] = outputs
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return captured


def golden_path() -> Path:
    return Path(__file__).resolve().parent / "golden" / "commands.json"


def load_golden() -> dict[str, list[str]]:
    return json.loads(golden_path().read_text(encoding="utf-8"))
