"""MOO/1 framing: the wire format every command depends on."""

from __future__ import annotations

import threading
import time

import pytest

from roonctl.errors import ConnectError, ProtocolError
from roonctl.moo import MooConnection, encode_complete, encode_continue, encode_request, parse_message

from .fake_core import CloseSilentCore


def test_request_framing_is_exact() -> None:
    raw = encode_request("com.roonlabs.transport:2/get_zones", 7, {})
    assert raw == (
        b"MOO/1 REQUEST com.roonlabs.transport:2/get_zones\n"
        b"Request-Id: 7\n"
        b"Content-Length: 2\n"
        b"Content-Type: application/json\n"
        b"\n"
        b"{}"
    )


def test_content_length_counts_utf8_bytes_not_characters() -> None:
    raw = encode_request("x/y", 1, {"name": "Björk"})
    head, body = raw.split(b"\n\n", 1)
    assert b"Content-Length: 17" in head
    assert len(body) == 17


def test_no_body_request_has_no_content_length() -> None:
    raw = encode_request("com.roonlabs.ping:1/ping", 3, None)
    assert b"Content-Length" not in raw
    assert raw.endswith(b"\n\n")


def test_parse_complete_json() -> None:
    message = parse_message(encode_complete(42, "Success", {"zones": []}))
    assert message.verb == "COMPLETE"
    assert message.name == "Success"
    assert message.request_id == 42
    assert message.body == {"zones": []}


def test_parse_continue_is_not_terminal() -> None:
    message = parse_message(encode_continue(9, "Changed", {"zones_changed": []}))
    assert message.verb == "CONTINUE"
    assert not message.is_success


def test_parse_tolerates_crlf() -> None:
    raw = b"MOO/1 COMPLETE Success\r\nRequest-Id: 4\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"
    message = parse_message(raw)
    assert message.request_id == 4
    assert message.body == {}


def test_parse_rejects_truncated_body() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Length: 10\nContent-Type: application/json\n\n{}"
    with pytest.raises(ProtocolError, match="does not match Content-Length"):
        parse_message(raw)


def test_parse_rejects_trailing_bytes_after_the_body() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id: 1\nContent-Length: 2\nContent-Type: application/json\n\n{}x"
    with pytest.raises(ProtocolError, match="does not match Content-Length"):
        parse_message(raw)


def test_parse_rejects_bad_request_id() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id: abc\n\n"
    with pytest.raises(ProtocolError, match="Request-Id"):
        parse_message(raw)


def test_parse_rejects_missing_header_separator() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id 1\n\n"
    with pytest.raises(ProtocolError, match="header"):
        parse_message(raw)


def test_parse_binary_payload() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id: 2\nContent-Length: 4\nContent-Type: image/jpeg\n\n\xff\xd8\xff\xd9"
    assert parse_message(raw).body == b"\xff\xd8\xff\xd9"


def test_parse_invalid_json_body() -> None:
    raw = b"MOO/1 COMPLETE Success\nRequest-Id: 2\nContent-Length: 1\nContent-Type: application/json\n\n{"
    with pytest.raises(ProtocolError, match="JSON"):
        parse_message(raw)


def test_frames_are_sent_as_binary_opcode() -> None:
    """Roon only answers MOO frames sent with the binary opcode (pyroon uses 0x2)."""
    import threading

    from roonctl.moo import MooConnection

    class StubSocket:
        def __init__(self) -> None:
            self.sent: list[tuple[bytes, int]] = []

        def send(self, data: bytes, opcode: int = 0x1) -> None:
            self.sent.append((data, opcode))

    stub = StubSocket()
    connection = object.__new__(MooConnection)
    connection._lock = threading.Lock()
    connection._ws = stub  # type: ignore[assignment]
    connection._send(b"MOO/1 REQUEST x\n\n")
    assert stub.sent == [(b"MOO/1 REQUEST x\n\n", 0x2)]


def test_close_shuts_the_socket_down_without_a_close_frame_or_reader_join() -> None:
    """Roon never answers close frames: close() must shut the socket, not send and wait."""
    import socket

    class RawSocket:
        def __init__(self) -> None:
            self.shutdown_calls: list[int] = []

        def shutdown(self, how: int) -> None:
            self.shutdown_calls.append(how)

    class StubSocket:
        def __init__(self) -> None:
            self.sock = RawSocket()
            self.did_shutdown = False

        def close(self, timeout: float | None = None) -> None:
            raise AssertionError("close() would send a close frame and wait for a reply")

        def shutdown(self) -> None:
            self.did_shutdown = True

    class StubReader:
        def join(self, timeout: float | None = None) -> None:
            raise AssertionError("close() must not join the reader on process exit")

    stub = StubSocket()
    connection = object.__new__(MooConnection)
    connection._lock = threading.Lock()
    connection._closed = threading.Event()
    connection._pending = {}
    connection._ws = stub  # type: ignore[assignment]
    connection._reader = StubReader()  # type: ignore[assignment]
    connection._close_reason = None
    connection.close()
    assert stub.sock.shutdown_calls == [socket.SHUT_RDWR]
    assert stub.did_shutdown


def test_a_core_that_never_answers_a_close_frame_costs_no_wait() -> None:
    """The real Core ignores close frames; closing must not wait for the reply it never sends."""
    server = CloseSilentCore().start()
    try:
        conn = MooConnection(f"ws://{server.host}:{server.port}/api")
        conn.request("com.roonlabs.ping:1/ping")
        start = time.monotonic()
        conn.close()
        elapsed = time.monotonic() - start
        assert elapsed < 0.05, f"close waited {elapsed * 1000:.0f} ms on a Core that ignores close frames"
        assert server.close_frames == 0, "a close frame was sent; the Core never answers one"
        assert conn.closed
    finally:
        server.stop()


def test_close_fails_a_pending_request_at_once() -> None:
    """A request in flight when the command exits gets the clean connect_closed error."""
    server = CloseSilentCore().start()
    try:
        conn = MooConnection(f"ws://{server.host}:{server.port}/api")
        errors: list[BaseException] = []

        def wait_for_an_unanswered_request() -> None:
            try:
                conn.request("com.roonlabs.browse:1/hang", timeout=5)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=wait_for_an_unanswered_request, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while "com.roonlabs.browse:1/hang" not in server.requests and time.monotonic() < deadline:
            time.sleep(0.005)
        assert "com.roonlabs.browse:1/hang" in server.requests
        start = time.monotonic()
        conn.close()
        worker.join(timeout=1.0)
        assert time.monotonic() - start < 0.05
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ConnectError)
        assert errors[0].code == "connect_closed"
    finally:
        server.stop()


def test_continue_subscribed_ends_the_subscribe_and_later_events_reach_the_handler() -> None:
    """The live Core answers subscribe_queue with CONTINUE Subscribed, never COMPLETE."""
    import threading

    from roonctl.moo import MooConnection

    class StubSocket:
        def send(self, data: bytes, opcode: int = 0x1) -> None:
            return None

    seen = []
    connection = object.__new__(MooConnection)
    connection._lock = threading.Lock()
    connection._pending = {}
    connection._subscriptions = {}
    connection._next_id = 10
    connection._next_subscription_key = 0
    connection._closed = threading.Event()
    connection._close_reason = None
    connection.protocol_errors = []
    connection._ws = StubSocket()  # type: ignore[assignment]
    request_id, pending = connection._start(
        "com.roonlabs.transport:2/subscribe_queue",
        {},
        None,
        complete_on=frozenset({"Subscribed"}),
        subscription_handler=seen.append,
    )
    connection._dispatch(parse_message(encode_continue(request_id, "Subscribed", {"items": []})))
    assert pending.event.is_set()
    assert pending.message is not None
    assert pending.message.body == {"items": []}
    assert seen == [], "the initial snapshot terminates the request; it is not a change event"
    connection._dispatch(parse_message(encode_continue(request_id, "Changed", {"items": [1]})))
    assert [message.name for message in seen] == ["Changed"]
