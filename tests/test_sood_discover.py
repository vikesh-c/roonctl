"""SOOD discovery over a real UDP socket on loopback."""

from __future__ import annotations

import socket
import threading
from typing import cast

import pytest

from roonctl.sood import (
    ROON_WS_PORT,
    SOOD_MULTICAST_IP,
    SOOD_PORT,
    SOOD_VERSION,
    CoreAnnouncement,
    decode_packet,
    default_targets,
    discover,
    encode_query,
    merge,
    send_queries,
)


def _reply(props: dict[str, str]) -> bytes:
    packet = bytearray(b"SOOD")
    packet.append(SOOD_VERSION)
    packet.extend(b"R")
    for key, value in props.items():
        key_bytes = key.encode()
        value_bytes = value.encode()
        packet.append(len(key_bytes))
        packet.extend(key_bytes)
        packet.extend(len(value_bytes).to_bytes(2, "big"))
        packet.extend(value_bytes)
    return bytes(packet)


def test_send_queries_retries_a_target_after_a_windows_icmp_error(monkeypatch) -> None:
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class PoisonedSocket:
        poisoned = True

        def sendto(self, packet: bytes, target: tuple[str, int]) -> int:
            if self.poisoned:
                self.poisoned = False
                raise ConnectionResetError(10054, "WSAECONNRESET")
            sent.append((packet, target))
            return len(packet)

    monkeypatch.setattr("roonctl.sood.time.sleep", lambda _seconds: None)
    sock = cast(socket.socket, PoisonedSocket())
    send_queries(sock, b"query", [("192.0.2.10", 9003), ("192.0.2.11", 9003)])
    assert sent == [(b"query", ("192.0.2.10", 9003)), (b"query", ("192.0.2.11", 9003))]


def test_discover_collects_a_reply() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(5)
        port = server.getsockname()[1]

        def responder() -> None:
            _query, address = server.recvfrom(4096)
            server.sendto(
                _reply(
                    {
                        "display_name": "Loopback Core",
                        "display_version": "2.75",
                        "core_id": "c1",
                        "unique_id": "u1",
                        "http_port": "9100",
                        "service_id": "00720724-5143-4a9b-abac-0e50cba674bb",
                    }
                ),
                address,
            )

        thread = threading.Thread(target=responder, daemon=True)
        thread.start()
        found = discover(timeout=1.0, targets=[("127.0.0.1", port)], query_id="test")
        thread.join(timeout=2)
    assert len(found) == 1
    assert found[0].display_name == "Loopback Core"
    assert found[0].port == ROON_WS_PORT
    assert found[0].host == "127.0.0.1"


def test_discover_ignores_a_windows_icmp_port_unreachable(monkeypatch) -> None:
    class ResetThenReplySocket:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.calls = 0

        def __enter__(self) -> ResetThenReplySocket:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def setsockopt(self, *_args: object) -> None:
            pass

        def bind(self, *_args: object) -> None:
            pass

        def sendto(self, *_args: object) -> None:
            pass

        def settimeout(self, *_args: object) -> None:
            pass

        def recvfrom(self, _size: int) -> tuple[bytes, tuple[str, int]]:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionResetError(10054, "WSAECONNRESET")
            if self.calls == 2:
                return (
                    _reply(
                        {
                            "display_name": "Reset Core",
                            "display_version": "2.75",
                            "core_id": "c1",
                            "unique_id": "u1",
                            "http_port": "9100",
                            "service_id": "00720724-5143-4a9b-abac-0e50cba674bb",
                        }
                    ),
                    ("127.0.0.1", SOOD_PORT),
                )
            raise TimeoutError

    monkeypatch.setattr(socket, "socket", ResetThenReplySocket)
    found = discover(timeout=0.3, targets=[("127.0.0.1", SOOD_PORT)], query_id="test")
    assert [core.display_name for core in found] == ["Reset Core"]


def test_merge_deduplicates_by_core_id() -> None:
    one = CoreAnnouncement(host="a", port=9330, display_name="One", core_id="c1", unique_id="u1")
    two = CoreAnnouncement(host="a", port=9330, display_name="One again", core_id="c1", unique_id="u1")
    three = CoreAnnouncement(host="b", port=9330, display_name="Two", core_id="c2", unique_id="u2")
    merged = merge([one, two, three])
    assert [core.core_id for core in merged] == ["c1", "c2"]


def test_decode_packet_handles_utf8_and_missing_port() -> None:
    packet = _reply({"http_port": "9100", "display_name": "Björk Core", "_replyaddr": "10.0.0.9"})
    decoded = decode_packet(packet, ("10.0.0.9", 9003))
    assert decoded is not None
    assert decoded.display_name == "Björk Core"
    assert decoded.host == "10.0.0.9"
    assert decode_packet(_reply({"display_name": "no port"}), ("1.2.3.4", 1)) is None


def test_decode_packet_rejects_a_reply_address_that_does_not_match_the_source() -> None:
    # Regression for H-1: a reply must come from the address it advertises, or any host
    # on the segment could relocate a configured Core and harvest its pairing token.
    spoofed = _reply({"http_port": "9100", "_replyaddr": "203.0.113.9", "display_name": "Core"})
    assert decode_packet(spoofed, ("192.0.2.5", 9003)) is None


def test_encode_query_rejects_an_oversized_property() -> None:
    with pytest.raises(ValueError, match="SOOD property is too long"):
        encode_query("x" * 65535)


def test_announcement_to_dict_keeps_only_the_fields_it_has() -> None:
    full = CoreAnnouncement(
        host="10.0.0.9",
        port=9330,
        display_name="Core",
        display_version="2.75",
        unique_id="u1",
        core_id="c1",
        http_port=9100,
    )
    assert full.to_dict() == {
        "display_name": "Core",
        "host": "10.0.0.9",
        "port": 9330,
        "display_version": "2.75",
        "unique_id": "u1",
        "core_id": "c1",
        "http_port": 9100,
    }
    assert CoreAnnouncement(host="h", port=9330, display_name="Bare").to_dict() == {
        "display_name": "Bare",
        "host": "h",
        "port": 9330,
    }


def test_decode_packet_treats_a_null_property_and_a_foreign_service_as_not_a_core() -> None:
    null_property = bytearray(b"SOOD" + bytes([SOOD_VERSION]) + b"R")
    null_property.extend(b"\x01a\xff\xff")  # value_length 65535 is Roon's explicit null
    assert decode_packet(bytes(null_property), ("1.2.3.4", 1)) is None
    assert decode_packet(_reply({"service_id": "some-other-service", "http_port": "9100"}), ("1.2.3.4", 1)) is None


def test_default_targets_are_the_multicast_group_and_broadcast() -> None:
    assert default_targets() == [(SOOD_MULTICAST_IP, SOOD_PORT), ("255.255.255.255", SOOD_PORT)]


@pytest.mark.parametrize(
    "body",
    [
        b"\x00",  # zero key length ends the property list
        b"\x01a",  # a key with no room for its two-byte length
        b"\x01a\x00\x05xx",  # a value longer than the packet
    ],
)
def test_decode_packet_survives_a_truncated_property(body: bytes) -> None:
    assert decode_packet(b"SOOD" + bytes([SOOD_VERSION]) + b"R" + body, ("1.2.3.4", 1)) is None


def test_decode_packet_rejects_a_non_numeric_http_port() -> None:
    assert decode_packet(_reply({"http_port": "not-a-port", "display_name": "Core"}), ("1.2.3.4", 1)) is None


class _Sock:
    def __init__(self, *, fail_send: bool = False, fail_recv: bool = False) -> None:
        self.fail_send = fail_send
        self.fail_recv = fail_recv
        self.sent: list[tuple[str, int]] = []

    def __enter__(self) -> _Sock:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def setsockopt(self, *_args: object) -> None:
        return None

    def bind(self, _address: tuple[str, int]) -> None:
        return None

    def settimeout(self, _timeout: float) -> None:
        return None

    def sendto(self, _data: bytes, address: tuple[str, int]) -> None:
        if self.fail_send:
            raise OSError("send failed")
        self.sent.append(address)

    def recvfrom(self, _size: int) -> tuple[bytes, tuple[str, int]]:
        raise OSError("receive failed")


def test_send_queries_skips_a_failed_target_and_rate_limits(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("roonctl.sood.time.sleep", sleeps.append)
    failing = _Sock(fail_send=True)
    send_queries(failing, b"SOOD", [("10.0.0.1", 9003)])  # type: ignore[arg-type]
    assert failing.sent == []
    working = _Sock()
    send_queries(working, b"SOOD", [(f"10.0.0.{index}", 9003) for index in range(64)])  # type: ignore[arg-type]
    assert len(working.sent) == 64
    assert sleeps == [0.001]


def test_discover_skips_an_interface_that_cannot_join(monkeypatch) -> None:
    monkeypatch.setattr("roonctl.sood.socket.socket", lambda *_args: _Sock(fail_recv=True))
    assert discover(timeout=0.01, targets=[], interfaces=["127.0.0.1"]) == []
    assert discover(timeout=0.01, targets=[], interfaces=["not-an-ip"]) == []


def test_discover_breaks_when_the_socket_cannot_receive(monkeypatch) -> None:
    monkeypatch.setattr("roonctl.sood.socket.socket", lambda *_args: _Sock(fail_recv=True))
    assert discover(timeout=1.0, targets=[]) == []


def test_discover_ignores_a_packet_that_is_not_a_core() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(5)
        port = server.getsockname()[1]

        def responder() -> None:
            _query, address = server.recvfrom(4096)
            server.sendto(b"garbage", address)
            server.sendto(
                _reply(
                    {
                        "display_name": "After garbage",
                        "http_port": "9100",
                    }
                ),
                address,
            )

        thread = threading.Thread(target=responder, daemon=True)
        thread.start()
        found = discover(timeout=1.0, targets=[("127.0.0.1", port)], query_id="test")
        thread.join(timeout=2)
    assert [core.display_name for core in found] == ["After garbage"]
