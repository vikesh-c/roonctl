"""The live watch stream, exercised as a real process so signals are real.

Every case waits for the event it needs on stdout instead of sleeping a fixed
interval. Cases that end the stream on purpose use sub-second keepalive and ping
timeouts so the process exits as soon as the behaviour under test has happened; the
reconnect cases keep the default timers, because a reconnect must finish inside them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from .fake_core import FakeRoonCore
from .helpers import run_cli


def _watch(args: list[str], env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - the argv is built here, not user input
        [sys.executable, "-m", "roonctl", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **env},
    )


def _read_until(process: subprocess.Popen[str], kind: str, seen: list[dict], *, limit: float = 10.0) -> None:
    """Read stdout until an event of ``kind`` arrives; never sleep on a guess."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        line = process.stdout.readline()  # type: ignore[union-attr]
        if not line:
            break
        seen.append(json.loads(line))
        if seen[-1]["event"] == kind:
            return
    raise AssertionError(f"no {kind} event within {limit}s; saw {seen}")


def _events(out: str) -> list[dict]:
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_watch_streams_ndjson_events(paired: dict[str, str], core: FakeRoonCore) -> None:
    process = _watch(["--json", "watch", "--zone", "Zone One", "--duration", "0.8", "--heartbeat", "0.1"], paired)
    seen: list[dict] = []
    _read_until(process, "snapshot", seen)
    core.emit_zone_change()
    out, err = process.communicate(timeout=15)
    seen.extend(_events(out))
    assert process.returncode == 0, err
    kinds = [event["event"] for event in seen]
    assert kinds[0] == "snapshot"
    assert "zone" in kinds
    assert kinds[-1] == "end"
    assert "heartbeat" in kinds
    assert seen[-1]["reason"] == "duration"


def test_watch_exits_3_when_the_core_drops_it(paired: dict[str, str], core: FakeRoonCore) -> None:
    process = _watch(["watch", "--zone", "Zone One", "--duration", "5", "--heartbeat", "0.1", "--no-reconnect"], paired)
    seen: list[dict] = []
    _read_until(process, "snapshot", seen)
    core.drop_connections()
    out, err = process.communicate(timeout=15)
    seen.extend(_events(out))
    assert process.returncode == 3, (out, err)
    assert seen[-1]["event"] == "end"
    assert seen[-1]["reason"] == "connection_lost"


def test_watch_detects_a_silent_core_and_exits_3(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A half-open socket never makes recv fail; two unanswered pings must end the stream."""
    started = time.monotonic()
    process = _watch(
        [
            "watch",
            "--zone",
            "Zone One",
            "--duration",
            "5",
            "--heartbeat",
            "0.1",
            "--keepalive",
            "0.2",
            "--ping-timeout",
            "0.2",
            "--no-reconnect",
        ],
        paired,
    )
    seen: list[dict] = []
    _read_until(process, "snapshot", seen)
    core.go_silent()
    out, err = process.communicate(timeout=15)
    seen.extend(_events(out))
    elapsed = time.monotonic() - started
    assert process.returncode == 3, (out, err)
    events = seen
    assert events[-1]["event"] == "end"
    assert events[-1]["reason"] == "connection_lost"
    # Two 0.2 s waits and two 0.2 s ping timeouts: it fails long before --duration.
    assert elapsed < 3, elapsed


def test_watch_reconnects_with_a_fresh_snapshot(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A dropped link is replaced, re-subscribed and re-snapshotted, then streams again.

    The default keepalive is kept on purpose. A closed socket is noticed at once, without
    any ping, but the replacement handshake must finish inside ``keepalive + ping_timeout``
    seconds. Short values there turned a slow runner into a ``connection_lost`` exit, so the
    test would race the clock instead of checking the reconnect.
    """
    process = _watch(["--json", "watch", "--zone", "Zone One", "--max-events", "3", "--heartbeat", "0"], paired)
    events: list[dict] = []
    _read_until(process, "snapshot", events)
    core.drop_connections()
    _read_until(process, "snapshot", events)
    core.emit_zone_change()
    out, err = process.communicate(timeout=15)
    events.extend(_events(out))
    assert process.returncode == 0, (out, err)
    snapshots = [index for index, event in enumerate(events) if event["event"] == "snapshot"]
    assert len(snapshots) == 2
    assert any(event["event"] == "zone" for event in events[snapshots[1] :])
    assert events[-1]["reason"] == "max_events"


def test_watch_reconnect_survives_a_slow_second_registration(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A Core that takes 0.7 s to answer the replacement handshake must not end the stream.

    With the default timers the handshake has ``keepalive + ping_timeout`` seconds, so a
    0.7 s answer is well inside it. The same stall under ``--keepalive 0.3 --ping-timeout 0.2``
    (the old test's flags) overruns the 0.5 s floor and ends in ``connection_lost``: that is
    what made ``test_watch_reconnects_with_a_fresh_snapshot`` flaky on a slow runner.
    """
    core.registration_stalls = {2: 0.7}
    process = _watch(["--json", "watch", "--zone", "Zone One", "--max-events", "3", "--heartbeat", "0"], paired)
    events: list[dict] = []
    _read_until(process, "snapshot", events)
    core.drop_connections()
    _read_until(process, "snapshot", events)
    core.emit_zone_change()
    out, err = process.communicate(timeout=15)
    events.extend(_events(out))
    assert process.returncode == 0, (out, err)
    assert core.registration_attempts == 2
    assert [event["event"] for event in events].count("snapshot") == 2
    assert events[-1]["reason"] == "max_events"


def test_watch_reconnect_under_a_half_second_window_ends_when_the_handshake_stalls(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """The failure the test above guards against, shown on purpose with the short timers."""
    core.registration_stalls = {2: 0.7}
    args = [
        "watch",
        "--zone",
        "Zone One",
        "--duration",
        "10",
        "--heartbeat",
        "0",
        "--keepalive",
        "0.3",
        "--ping-timeout",
        "0.2",
    ]
    process = _watch(args, paired)
    events: list[dict] = []
    _read_until(process, "snapshot", events)
    core.drop_connections()
    out, err = process.communicate(timeout=15)
    events.extend(_events(out))
    assert process.returncode == 3, (out, err)
    assert events[-1]["reason"] == "connection_lost"


def test_watch_unknown_zone_fails_before_streaming(paired: dict[str, str]) -> None:
    env = {**os.environ, **paired}
    result = subprocess.run(
        [sys.executable, "-m", "roonctl", "watch", "--zone", "Nowhere", "--duration", "1"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=15,
    )
    assert result.returncode == 5
    payload = json.loads(result.stderr)
    assert payload["error"]["code"] == "zone_not_found"


def test_watch_outputs_reports_the_snapshot_and_changes(paired: dict[str, str], core: FakeRoonCore) -> None:
    process = _watch(["--json", "watch", "--outputs", "--max-events", "2", "--heartbeat", "0"], paired)
    events: list[dict] = []
    _read_until(process, "snapshot", events)
    core.emit_output_change()
    out, err = process.communicate(timeout=15)
    events.extend(_events(out))
    assert process.returncode == 0, err
    snapshot = next(event for event in events if event["event"] == "snapshot")
    assert [output["output_id"] for output in snapshot["outputs"]] == ["out-living", "out-office"]
    changed = [event for event in events if event["event"] == "output"]
    assert changed and changed[0]["change"] == "changed"
    assert changed[0]["output"]["display_name"] == "Zone One"


def test_watch_outputs_refuses_a_zone(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--json", "watch", "--outputs", "--zone", "Zone One", "--duration", "1"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"
