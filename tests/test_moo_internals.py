"""The decoder's error paths and the connection's dispatch/close edges.

These are the places a real Roon Core reaches only when something is wrong: a bad
frame, a peer that vanishes mid-request, a subscription that is refused, a handler
that raises. The happy paths live in test_moo.py and the fake-Core tests.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from roonctl.errors import ConnectError, ProtocolError
from roonctl.moo import (
    MooConnection,
    MooMessage,
    _decode_body,
    _parse_first_line,
    _Pending,
    parse_message,
)


class StubSocket:
    """The slice of websocket-client the connection touches, with injectable faults."""

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, int]] = []
        self.close_timeouts: list[float | None] = []
        self.did_shutdown = False
        self.send_error: Exception | None = None
        self.recv_error: Exception | None = None
        self.frames: list[bytes | str] = []

    def send(self, payload: bytes | str, opcode: int = 0x1) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((payload, opcode))  # type: ignore[arg-type]

    def recv(self) -> bytes | str:
        if self.recv_error is not None:
            raise self.recv_error
        if self.frames:
            return self.frames.pop(0)
        raise AssertionError("recv called with no frames queued")

    def settimeout(self, timeout: float | None) -> None:
        pass

    def close(self, timeout: float | None = None) -> None:
        self.close_timeouts.append(timeout)

    def shutdown(self) -> None:
        self.did_shutdown = True


def connection(sock: StubSocket | None = None) -> tuple[MooConnection, StubSocket]:
    """A MooConnection with no reader thread, so each internal can be called alone."""
    stub = sock or StubSocket()
    conn = object.__new__(MooConnection)
    conn.url = "ws://stub"
    conn._lock = threading.Lock()
    conn._pending = {}
    conn._subscriptions = {}
    conn._next_id = 10
    conn._next_subscription_key = 0
    conn._closed = threading.Event()
    conn._socket_closed = False
    conn._close_reason = None
    conn._last_message_at = time.monotonic()
    conn.protocol_errors = []
    conn._failure = None
    conn._ws = stub  # type: ignore[assignment]
    conn._reader = threading.current_thread()  # close() must not join itself
    return conn, stub


def message(
    verb: str = "COMPLETE",
    name: str = "Success",
    request_id: int = 1,
    body: Any = None,
    *,
    service: str | None = None,
    method: str | None = None,
) -> MooMessage:
    return MooMessage(verb=verb, name=name, request_id=request_id, body=body, service=service, method=method)


def test_is_complete_distinguishes_continue_from_complete() -> None:
    assert message().is_complete
    assert not message(verb="CONTINUE").is_complete


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        (b"HTTP/1.1 COMPLETE Success\nRequest-Id: 1\n\n", "bad MOO first line"),
        (b"MOO/1 COMPLETE\nRequest-Id: 1\n\n", "bad MOO first line"),
        (b"MOO/1 REQUEST play\nRequest-Id: 1\n\n", "bad MOO request name"),
        (b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Type: application/json\n\n", "no Content-Length"),
        (b"MOO/1 COMPLETE Success\nRequest-Id: 1\n\n{}", "no Content-Length"),
        (
            b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Length: x\nContent-Type: application/json\n\n",
            "not an integer",
        ),
        (
            b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Length: -1\nContent-Type: application/json\n\n",
            "out of range",
        ),
        (
            b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Length: 2\n\n{}",
            "no Content-Type",
        ),
        (b"\nRequest-Id: 1\n\n", "empty first line"),
    ],
)
def test_parse_rejects_broken_framing(raw: bytes, match: str) -> None:
    with pytest.raises(ProtocolError, match=match):
        parse_message(raw)


def test_parse_accepts_a_continue_instead_of_a_request() -> None:
    verb, name, service, method = _parse_first_line("MOO/1 CONTINUE Changed")
    assert (verb, name, service, method) == ("CONTINUE", "Changed", None, None)


def test_decode_body_returns_non_json_payloads_as_bytes() -> None:
    headers = {"Content-Length": "4", "Content-Type": "image/jpeg"}
    assert _decode_body(headers, b"\xff\xd8\xff\xd9") == b"\xff\xd8\xff\xd9"


def test_notify_refuses_a_closed_connection() -> None:
    conn, _ = connection()
    conn._closed.set()
    conn._close_reason = "connection lost: gone"
    with pytest.raises(ConnectError, match="connection lost: gone"):
        conn.notify("x/y")


def test_wait_reports_the_close_when_the_link_dies_under_a_request() -> None:
    conn, _ = connection()
    pending = _Pending()
    conn._closed.set()
    conn._close_reason = "the Core closed the connection"
    with pytest.raises(ConnectError, match="the Core closed the connection"):
        conn._wait(7, pending, "x/y", 0.05)


def test_wait_reports_a_missing_reply_after_a_bare_wakeup() -> None:
    conn, _ = connection()
    pending = _Pending()
    pending.event.set()
    with pytest.raises(ConnectError, match="closed before the Core replied"):
        conn._wait(7, pending, "x/y", 0.05)


def test_send_wraps_a_socket_failure_as_a_connect_error() -> None:
    stub = StubSocket()
    stub.send_error = OSError("pipe is gone")
    conn, _ = connection(stub)
    with pytest.raises(ConnectError, match="cannot write"):
        conn._send(b"frame")


def test_send_quietly_swallows_a_dead_socket() -> None:
    stub = StubSocket()
    stub.send_error = OSError("pipe is gone")
    conn, _ = connection(stub)
    conn._send_quietly(b"frame")  # must not raise: nobody is waiting for an answer


def test_close_reason_is_public() -> None:
    conn, _ = connection()
    conn._close_reason = "malformed frame from the Core: bad"
    assert conn.close_reason == "malformed frame from the Core: bad"


def test_close_closes_the_socket_even_after_fail_all() -> None:
    conn, stub = connection()
    conn._fail_all()
    conn.close()
    assert conn.closed
    assert stub.close_timeouts == []
    assert stub.did_shutdown


def test_fail_all_leaves_an_already_answered_request_alone() -> None:
    conn, _ = connection()
    answered = _Pending(message=message(request_id=3))
    conn._pending[3] = answered
    conn._fail_all(ProtocolError("bad frame"))
    assert answered.error is None
    assert answered.event.is_set()


def test_read_loop_records_a_lost_link_and_closes_once() -> None:
    stub = StubSocket()
    stub.recv_error = OSError("connection reset")
    conn, _ = connection(stub)
    conn._read_loop()
    assert conn.close_reason == "connection lost: connection reset"
    assert conn.closed
    assert stub.close_timeouts == []
    assert stub.did_shutdown


def test_read_loop_records_a_clean_peer_close() -> None:
    stub = StubSocket()
    stub.frames = [b""]
    conn, _ = connection(stub)
    conn._read_loop()
    assert conn.close_reason == "the Core closed the connection"


def test_read_loop_fails_requests_on_a_malformed_frame() -> None:
    stub = StubSocket()
    stub.frames = [b"not a MOO frame\n\n"]
    conn, _ = connection(stub)
    pending = _Pending()
    conn._pending[10] = pending
    conn._read_loop()
    assert conn.protocol_errors
    assert conn.close_reason is not None and conn.close_reason.startswith("malformed frame")
    assert isinstance(pending.error, ProtocolError)
    assert isinstance(conn.failure, ProtocolError)


def test_dispatch_answers_a_ping_request() -> None:
    conn, stub = connection()
    conn._dispatch(message(verb="REQUEST", name="ping", request_id=4, service="com.roonlabs.ping:1", method="ping"))
    assert stub.sent
    assert b"COMPLETE Success" in stub.sent[0][0]
    conn._dispatch(message(verb="REQUEST", name="other", request_id=5, service="svc", method="method"))
    assert b"InvalidRequest" in stub.sent[1][0]


def test_dispatch_ignores_a_continue_with_no_waiter() -> None:
    conn, _ = connection()
    conn._dispatch(message(verb="CONTINUE", name="Changed", request_id=99))
    assert conn.protocol_errors == []


def test_dispatch_calls_a_continue_handler() -> None:
    conn, _ = connection()
    seen: list[MooMessage] = []
    conn._pending[11] = _Pending(on_continue=seen.append)
    conn._dispatch(message(verb="CONTINUE", name="Changed", request_id=11))
    assert [item.name for item in seen] == ["Changed"]


def test_a_raising_continue_handler_ends_the_connection_with_a_protocol_error() -> None:
    conn, stub = connection()

    def explode(_msg: MooMessage) -> None:
        raise RuntimeError("handler bug")

    conn._pending[11] = _Pending(on_continue=explode)
    conn._dispatch(message(verb="CONTINUE", name="Changed", request_id=11))
    failure = conn.failure
    assert isinstance(failure, ProtocolError)
    assert "handler bug" in failure.message
    assert conn.closed
    assert conn.close_reason is not None and "subscription handler failed" in conn.close_reason
    assert len(conn.protocol_errors) == 1
    assert stub.close_timeouts == []
    assert stub.did_shutdown


def test_dispatch_complete_wakes_the_waiter() -> None:
    conn, _ = connection()
    pending = _Pending()
    conn._pending[12] = pending
    conn._dispatch(message(verb="COMPLETE", name="Success", request_id=12))
    assert pending.event.is_set()
    assert pending.message is not None


def test_dispatch_complete_for_an_unsubscribed_handler() -> None:
    conn, _ = connection()
    seen: list[MooMessage] = []
    conn._subscriptions[13] = seen.append
    conn._dispatch(message(verb="COMPLETE", name="Unsubscribed", request_id=13))
    assert seen
    assert 13 not in conn._subscriptions


def test_subscribe_failure_names_the_response_and_forgets_the_handler() -> None:
    conn, _ = connection()

    def fake_start(*_args: Any, **_kwargs: Any) -> tuple[int, _Pending]:
        return 21, _Pending()

    def fake_wait(*_args: Any, **_kwargs: Any) -> MooMessage:
        return message(verb="CONTINUE", name="NotAuthorized", request_id=21)

    conn._start = fake_start  # type: ignore[method-assign]
    conn._wait = fake_wait  # type: ignore[method-assign]
    with pytest.raises(ProtocolError, match="NotAuthorized"):
        conn.subscribe("com.roonlabs.transport:2", "queue", {}, lambda _msg: None)
    assert conn._subscriptions == {}
