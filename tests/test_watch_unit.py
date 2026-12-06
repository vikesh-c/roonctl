"""In-process watch: the event pump that a real process cannot cover."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from roonctl.client import RoonClient
from roonctl.errors import ConnectError, ProtocolError, RoonTimeout
from roonctl.tokens import TokenStore
from roonctl.watch import (
    DEFAULT_SILENT_EXIT_SECONDS,
    WatchOptions,
    WatchSession,
    _emit_changed,
    _emit_outputs,
    _reconnect,
    _Stream,
    silent_detection_seconds,
    silent_exit_seconds,
    watch,
)

from .fake_core import CORE_ID, TOKEN, FakeRoonCore
from .helpers import run_cli


def _client(core: FakeRoonCore, tmp_path) -> RoonClient:
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set(CORE_ID, TOKEN)
    return RoonClient.connect(core.host, core.port, tokens=tokens, timeout=5)


def test_watch_emits_snapshot_event_and_end(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    events: list[dict] = []
    try:
        threading.Thread(target=lambda: (time.sleep(0.15), core.emit_zone_change()), daemon=True).start()
        assert watch(client, WatchOptions(zone_query="Zone One", duration=0.6, heartbeat=0.05), events.append) == 0
    finally:
        client.close()
    assert events[0]["event"] == "snapshot"
    assert events[0]["zone_id"] == "zone-living"
    assert any(event["event"] == "zone" and event["change"] == "changed" for event in events)
    assert any(event["event"] == "heartbeat" for event in events)
    assert events[-1]["event"] == "end"
    assert events[-1]["reason"] == "duration"


def test_watch_includes_the_queue_snapshot(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    events: list[dict] = []
    try:
        watch(
            client,
            WatchOptions(zone_query="Zone One", include_queue=True, duration=0.3, heartbeat=0.05),
            events.append,
        )
    finally:
        client.close()
    snapshot = events[0]
    assert snapshot["event"] == "snapshot"
    assert len(snapshot["queue_items"]) == 2


def test_watch_fails_when_a_subscriber_handler_raises(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    """A handler bug must end the stream with an error, not a healthy-looking exit."""
    from roonctl import watch as watch_module

    def explode(_self: WatchSession, _message: object) -> None:
        raise RuntimeError("handler bug")

    monkeypatch.setattr(watch_module.WatchSession, "_zone_handler", explode)
    client = _client(core, tmp_path)
    events: list[dict] = []

    def emit_until_closed() -> None:
        deadline = time.monotonic() + 3
        while not client.conn.closed and time.monotonic() < deadline:
            core.emit_zone_change()
            time.sleep(0.01)

    try:
        threading.Thread(target=emit_until_closed, daemon=True).start()
        with pytest.raises(ProtocolError) as raised:
            watch(client, WatchOptions(zone_query="Zone One", duration=5, heartbeat=0.05), events.append)
    finally:
        client.close()
    assert raised.value.code == "protocol_error"
    assert "subscription handler failed" in raised.value.message
    ends = [event for event in events if event["event"] == "end"]
    assert len(ends) == 1 and ends[0]["reason"] == "protocol_error"


def test_watch_cli_reports_a_subscriber_handler_failure_as_exit_10(
    core: FakeRoonCore, paired: dict[str, str], monkeypatch
) -> None:
    """The process must fail loudly, with the documented error object, not exit 0."""
    from roonctl import watch as watch_module

    def explode(_self: WatchSession, _message: object) -> None:
        raise RuntimeError("handler bug")

    monkeypatch.setattr(watch_module.WatchSession, "_zone_handler", explode)
    stop = threading.Event()

    def emit_until_closed() -> None:
        deadline = time.monotonic() + 3
        while not stop.is_set() and time.monotonic() < deadline:
            core.emit_zone_change()
            time.sleep(0.01)

    thread = threading.Thread(target=emit_until_closed, daemon=True)
    thread.start()
    try:
        code, out, err = run_cli(["watch", "--zone", "Zone One", "--duration", "5"], paired)
    finally:
        stop.set()
        thread.join(timeout=1)
    assert code == 10, err
    assert json.loads(err)["error"]["code"] == "protocol_error"
    end = json.loads(out.splitlines()[-1])
    assert end["event"] == "end" and end["reason"] == "protocol_error"


def test_watch_stops_at_max_events(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    events: list[dict] = []
    try:
        watch(client, WatchOptions(zone_query="Zone One", duration=5, max_events=1, heartbeat=0.05), events.append)
    finally:
        client.close()
    assert [event["event"] for event in events] == ["snapshot", "end"]
    assert events[-1]["reason"] == "max_events"


def test_watch_queue_needs_a_zone(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    try:
        with pytest.raises(Exception, match="zone"):
            watch(client, WatchOptions(include_queue=True, duration=0.1), lambda _event: None)
    finally:
        client.close()


def test_emit_changed_filters_seek_and_removals() -> None:
    seek = _emit_changed({"zones_seek_changed": [{"zone_id": "z1", "seek_position": 12}]}, "z1", True)
    assert seek == [{"event": "seek", "zone_id": "z1", "seek_position": 12, "queue_time_remaining": None}]
    assert _emit_changed({"zones_seek_changed": [{"zone_id": "z1", "seek_position": 12}]}, "z1", False) == []
    assert _emit_changed({"zones_seek_changed": [{"zone_id": "z2", "seek_position": 12}]}, "z1", True) == []
    removed = _emit_changed({"zones_removed": ["z1", "z2"]}, "z1", True)
    assert removed == [{"event": "zone_removed", "zone_id": "z1"}]
    added = _emit_changed({"zones_added": [{"zone_id": "z1", "display_name": "One"}]}, "z1", True)
    assert added[0]["change"] == "added"
    assert _emit_changed({"zones": "nope"}, None, True) == []


def test_emit_outputs_covers_added_changed_and_removed() -> None:
    events = _emit_outputs(
        {
            "outputs": [{"output_id": "o1", "display_name": "One"}],
            "outputs_changed": [{"output_id": "o2", "display_name": "Two"}],
            "outputs_removed": ["o3", "o4"],
            "other": [{"output_id": "o5", "display_name": "Five"}],
        }
    )
    assert events == [
        {"event": "output", "change": "added", "output": {"output_id": "o1", "display_name": "One"}},
        {"event": "output", "change": "changed", "output": {"output_id": "o2", "display_name": "Two"}},
        {"event": "output_removed", "output_id": "o3"},
        {"event": "output_removed", "output_id": "o4"},
    ]


def test_stream_stops_counting_after_a_stop_and_resumes() -> None:
    seen: list[dict] = []
    stream = _Stream(WatchOptions(max_events=2), seen.append)
    stream.send({"event": "one"})
    stream.send({"event": "two"})
    assert stream.reason == "max_events"
    stream.send({"event": "three"})
    assert [event["event"] for event in seen] == ["one", "two"]
    stream.stop("signal")
    stream.resume()
    assert stream.reason == "signal"
    stream.send({"event": "four"})
    assert seen[-1]["event"] == "four"


def test_handlers_pump_zone_output_and_queue_events(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    options = WatchOptions(include_queue=True, include_outputs=True)
    session = WatchSession(client, options, _Stream(options, lambda _event: None))
    try:
        session.zone_id = "zone-living"
        session._zone_handler(
            SimpleNamespace(
                name="Changed",
                body={"zones_changed": [{"zone_id": "zone-living", "display_name": "Zone One"}]},
            )
        )
        assert session.events.get_nowait()["change"] == "changed"
        session._output_handler(SimpleNamespace(name="Changed", body={"outputs_removed": ["out-1"]}))
        output = session.events.get_nowait()
        assert output == {"event": "output_removed", "output_id": "out-1"}
        session._queue_handler(
            SimpleNamespace(name="Changed", body={"items": [{"queue_item_id": 1, "title": "x"}], "changes": []})
        )
        assert session.events.get_nowait()["items"] == [{"queue_item_id": 1, "title": "x"}]
        session._queue_handler(SimpleNamespace(name="Subscribed", body={}))
        assert session.events.empty()
    finally:
        client.close()


def test_handlers_stop_on_an_unsubscribed_message(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    options = WatchOptions()
    stream = _Stream(options, lambda _event: None)
    session = WatchSession(client, options, stream)
    try:
        session._zone_handler(SimpleNamespace(name="Unsubscribed", body={}))
        assert stream.reason == "unsubscribed"
        stream.resume()
        session._output_handler(SimpleNamespace(name="Unsubscribed", body={}))
        assert stream.reason == "unsubscribed"
    finally:
        client.close()


def test_keepalive_disabled_and_recent_messages_never_fail(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    try:
        assert (
            WatchSession(
                client, WatchOptions(keepalive=0), _Stream(WatchOptions(keepalive=0), lambda _e: None)
            )._keepalive_failed()
            is False
        )
        options = WatchOptions(keepalive=0.05, ping_timeout=0.01)
        session = WatchSession(client, options, _Stream(options, lambda _event: None))
        client.conn._last_message_at = time.monotonic()
        assert session._keepalive_failed() is False
        assert session._misses == 0
    finally:
        client.close()


def test_keepalive_two_missed_pings_mean_connection_lost(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    client = _client(core, tmp_path)
    options = WatchOptions(keepalive=0.05, ping_timeout=0.01, max_misses=2)
    session = WatchSession(client, options, _Stream(options, lambda _event: None))
    try:
        client.conn._last_message_at = 0.0
        session._last_ping_at = 0.0

        def no_pong(*, timeout: float) -> None:
            raise RoonTimeout("no pong")

        monkeypatch.setattr(client.conn, "ping", no_pong)
        assert session._keepalive_failed() is False
        session._last_ping_at = 0.0
        assert session._keepalive_failed() is True
    finally:
        client.close()


def test_keepalive_a_pong_resets_the_miss_count(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    client = _client(core, tmp_path)
    options = WatchOptions(keepalive=0.05, ping_timeout=0.01, max_misses=2)
    session = WatchSession(client, options, _Stream(options, lambda _event: None))
    try:
        client.conn._last_message_at = 0.0
        session._last_ping_at = 0.0
        session._misses = 1
        monkeypatch.setattr(client.conn, "ping", lambda *, timeout: None)  # noqa: ARG005 - signature match
        assert session._keepalive_failed() is False
        assert session._misses == 0
    finally:
        client.close()


def test_keepalive_reports_a_closed_socket_at_once(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    options = WatchOptions(keepalive=0.05, ping_timeout=0.01)
    session = WatchSession(client, options, _Stream(options, lambda _event: None))
    client.conn._last_message_at = 0.0
    session._last_ping_at = 0.0
    client.close()
    assert session._keepalive_failed() is True


def test_heartbeat_respects_the_interval(core: FakeRoonCore, tmp_path) -> None:
    seen: list[dict] = []
    client = _client(core, tmp_path)
    options = WatchOptions(heartbeat=0.0)
    stream = _Stream(options, seen.append)
    session = WatchSession(client, options, stream)
    try:
        session._send_heartbeat_if_due()
        assert seen == []
        options = WatchOptions(heartbeat=10.0)
        session = WatchSession(client, options, _Stream(options, seen.append))
        session._send_heartbeat_if_due()
        assert seen == []
    finally:
        client.close()


def test_tick_uses_the_smallest_of_the_live_timers(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    try:
        options = WatchOptions(heartbeat=0.0, keepalive=0.0)
        session = WatchSession(client, options, _Stream(options, lambda _event: None))
        assert session._tick() >= 0.02
        assert session._tick() <= 0.25
        duration = WatchOptions(duration=0.05, heartbeat=5.0)
        timed = WatchSession(client, duration, _Stream(duration, lambda _event: None))
        # Deadline arithmetic can overshoot the nominal duration by a clock tick.
        assert timed._tick() <= 0.05 + 1e-6
    finally:
        client.close()


def test_reconnect_without_a_factory_keeps_the_attempt_count(core: FakeRoonCore, tmp_path) -> None:
    client = _client(core, tmp_path)
    try:
        stream = _Stream(WatchOptions(), lambda _event: None)
        assert _reconnect(stream, client, 2, 0.5) == (None, 2)
    finally:
        client.close()


def test_reconnect_factory_failure_returns_none(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    client = _client(core, tmp_path)

    def refuse(_budget: float) -> RoonClient:
        raise ConnectError("no route")

    monkeypatch.setattr("roonctl.watch.time.sleep", lambda _seconds: None)
    try:
        stream = _Stream(WatchOptions(reconnect_factory=refuse), lambda _event: None)
        assert _reconnect(stream, client, 2, 0.5) == (None, 2)
    finally:
        client.close()


def test_reconnect_replaces_and_closes_the_old_client(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    old = _client(core, tmp_path)
    new = _client(core, tmp_path)
    monkeypatch.setattr("roonctl.watch.time.sleep", lambda _seconds: None)
    try:
        stream = _Stream(WatchOptions(reconnect_factory=lambda _budget: new), lambda _event: None)
        replacement, attempts = _reconnect(stream, old, 1, 0.5)
        assert replacement is new
        assert attempts == 1
        assert old.conn.closed
    finally:
        new.close()


def test_watch_a_failed_reconnect_handshake_ends_with_exit_3(core: FakeRoonCore, tmp_path, monkeypatch) -> None:
    """A replacement connection that dies during start() is still a lost link."""
    original_start = WatchSession.start
    calls = {"count": 0}

    def flaky_start(self) -> None:
        calls["count"] += 1
        if calls["count"] > 1:
            raise ConnectError("the Core vanished during the handshake", code="connect_closed")
        original_start(self)

    monkeypatch.setattr(WatchSession, "start", flaky_start)
    first = _client(core, tmp_path)
    replacement = _client(core, tmp_path)
    events: list[dict] = []
    try:
        thread = threading.Thread(target=lambda: (time.sleep(0.2), core.drop_connections()), daemon=True)
        thread.start()
        code = watch(
            first,
            WatchOptions(
                zone_query="Zone One",
                duration=2.0,
                heartbeat=0.05,
                keepalive=0.1,
                ping_timeout=0.05,
                reconnect_factory=lambda _budget: replacement,
            ),
            events.append,
        )
    finally:
        replacement.close()
    assert code == 3
    assert events[-1]["event"] == "end"
    assert events[-1]["reason"] == "connection_lost"


def test_silent_timings_follow_the_options() -> None:
    """The documented tail is arithmetic on the defaults, not a magic number."""
    assert silent_detection_seconds(WatchOptions()) == 12.0
    assert silent_detection_seconds(WatchOptions(keepalive=0)) == 0.0
    assert silent_detection_seconds(WatchOptions(keepalive=0.2, ping_timeout=0.2)) == pytest.approx(0.6)
    assert silent_detection_seconds(WatchOptions(keepalive=1, ping_timeout=3)) == 7.0
    assert silent_exit_seconds(WatchOptions(), reconnect=False) == 12.0
    assert silent_exit_seconds(WatchOptions()) == 19.0
    assert DEFAULT_SILENT_EXIT_SECONDS == 19.0


def test_a_lost_link_skips_the_unsubscribe_wait(core: FakeRoonCore, tmp_path) -> None:
    """On a dead link an unsubscribe would block for its reply timeout; don't try."""
    client = _client(core, tmp_path)
    options = WatchOptions()
    session = WatchSession(client, options, _Stream(options, lambda _event: None))
    closed: list[bool] = []

    class Recorder:
        def close(self) -> None:
            closed.append(True)

    try:
        session._subscriptions.append(Recorder())  # type: ignore[arg-type]
        session.close(lost=True)
        assert closed == []
        session._subscriptions.append(Recorder())  # type: ignore[arg-type]
        session.close()
        assert closed == [True]
    finally:
        client.close()


def test_watch_reconnects_and_keeps_streaming(core: FakeRoonCore, tmp_path) -> None:
    clients: list[RoonClient] = []

    def factory(_budget: float) -> RoonClient:
        client = _client(core, tmp_path)
        clients.append(client)
        return client

    first = _client(core, tmp_path)
    events: list[dict] = []
    try:
        thread = threading.Thread(target=lambda: (time.sleep(0.3), core.drop_connections()), daemon=True)
        thread.start()
        code = watch(
            first,
            WatchOptions(
                zone_query="Zone One",
                duration=1.2,
                heartbeat=0.1,
                keepalive=0.15,
                ping_timeout=0.05,
                reconnect_factory=factory,
            ),
            events.append,
        )
    finally:
        for client in clients:
            client.close()
    assert code == 0
    assert events[-1]["reason"] == "duration"
    assert sum(1 for event in events if event["event"] == "snapshot") == 2


def test_reconnect_handshake_is_bounded_by_the_liveness_window(core: FakeRoonCore, tmp_path) -> None:
    """A silent-but-accepting Core cannot stretch reconnect past one liveness window.

    Without an absolute deadline the replacement handshake waits out the full client
    timeout on each of several requests. Here the whole replacement must fit inside
    keepalive + ping_timeout, so the stream reaches exit 3 in about a second.
    """
    first = _client(core, tmp_path)
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set(CORE_ID, TOKEN)
    events: list[dict] = []
    budgets: list[float] = []

    def reconnect(budget: float) -> RoonClient:
        budgets.append(budget)
        return RoonClient.connect(
            core.host,
            core.port,
            tokens=tokens,
            timeout=budget,
            deadline=time.monotonic() + budget,
        )

    started = time.monotonic()
    try:
        thread = threading.Thread(
            target=lambda: (time.sleep(0.2), core.go_silent(), core.drop_connections()), daemon=True
        )
        thread.start()
        code = watch(
            first,
            WatchOptions(
                zone_query="Zone One",
                duration=10.0,
                heartbeat=10.0,
                keepalive=0.2,
                ping_timeout=0.1,
                reconnect_attempts=3,
                reconnect_factory=reconnect,
            ),
            events.append,
        )
    finally:
        core.wake()
        first.close()
    elapsed = time.monotonic() - started
    assert code == 3
    assert budgets, "the reconnect factory was never asked for a replacement"
    assert max(budgets) <= 0.5
    assert events[-1]["reason"] == "connection_lost"
    assert elapsed < 3.0, f"reconnect took {elapsed:.1f}s, not the bounded liveness window"
