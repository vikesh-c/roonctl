"""SOOD: Roon's UDP discovery protocol, so users do not have to know an IP.

A query is ``SOOD`` + version 2 + ``Q`` + length-prefixed key/value pairs, sent to
``239.255.90.90:9003`` (and the subnet broadcast address). A Core answers with the
same envelope and properties including ``http_port``, ``display_name`` and
``unique_id``. Discovery is best-effort by design: containers, VLANs and WSL NAT
often block multicast, which is why every command also accepts an explicit host.
"""

from __future__ import annotations

import contextlib
import socket
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

SOOD_VERSION = 2
SOOD_PORT = 9003
SOOD_MULTICAST_IP = "239.255.90.90"
ROON_SERVICE_ID = "00720724-5143-4a9b-abac-0e50cba674bb"
ROON_WS_PORT = 9330


@dataclass(frozen=True)
class CoreAnnouncement:
    """One Core that answered a SOOD query.

    ``port`` is the WebSocket port extensions connect to (9330). SOOD's own
    ``http_port`` is the Core's HTTP UI port and is kept separately.
    """

    host: str
    port: int
    display_name: str
    display_version: str | None = None
    unique_id: str | None = None
    core_id: str | None = None
    service_id: str | None = None
    http_port: int | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "display_name": self.display_name,
            "host": self.host,
            "port": self.port,
        }
        if self.display_version:
            payload["display_version"] = self.display_version
        if self.unique_id:
            payload["unique_id"] = self.unique_id
        if self.core_id:
            payload["core_id"] = self.core_id
        if self.http_port:
            payload["http_port"] = self.http_port
        return payload


def encode_query(query_id: str | None = None) -> bytes:
    """Build a SOOD query for Roon Cores."""
    props = (
        ("_tid", query_id or str(uuid.uuid4())),
        ("query_service_id", ROON_SERVICE_ID),
    )
    packet = bytearray(b"SOOD")
    packet.append(SOOD_VERSION)
    packet.extend(b"Q")
    for key, value in props:
        key_bytes = key.encode("utf-8")
        value_bytes = value.encode("utf-8")
        if len(key_bytes) > 255 or len(value_bytes) > 65534:
            raise ValueError("SOOD property is too long")
        packet.append(len(key_bytes))
        packet.extend(key_bytes)
        packet.extend(len(value_bytes).to_bytes(2, "big"))
        packet.extend(value_bytes)
    return bytes(packet)


def _read_props(data: bytes, start: int) -> dict[str, str | None]:
    props: dict[str, str | None] = {}
    position = start
    while position < len(data):
        key_length = data[position]
        position += 1
        if key_length == 0 or position + key_length > len(data):
            break
        key = data[position : position + key_length].decode("utf-8", errors="replace")
        position += key_length
        if position + 2 > len(data):
            break
        value_length = int.from_bytes(data[position : position + 2], "big")
        position += 2
        if value_length == 65535:
            props[key] = None
            continue
        if position + value_length > len(data):
            break
        props[key] = data[position : position + value_length].decode("utf-8", errors="replace")
        position += value_length
    return props


def decode_packet(data: bytes, source: tuple[str, int] | None = None) -> CoreAnnouncement | None:
    """Decode a SOOD reply. Returns ``None`` for anything that is not a Roon Core."""
    if len(data) < 6 or data[:4] != b"SOOD" or data[4] != SOOD_VERSION:
        return None
    props = _read_props(data, 6)
    service_id = props.get("service_id")
    if service_id is not None and service_id != ROON_SERVICE_ID:
        return None
    # The UDP source is authoritative. A reply that advertises a different address is
    # not from the Core it claims to be, and trusting it would let any host on the
    # segment point discovery (and the stored pairing token) at itself.
    source_host = source[0] if source else None
    claimed_host = props.get("_replyaddr")
    if claimed_host is not None and source_host is not None and claimed_host != source_host:
        return None
    host = source_host or claimed_host
    raw_http_port = props.get("http_port")
    if not host or raw_http_port is None:
        return None
    try:
        http_port = int(raw_http_port)
    except ValueError:
        return None
    display_name = props.get("display_name") or props.get("name") or host
    return CoreAnnouncement(
        host=host,
        port=ROON_WS_PORT,
        display_name=display_name,
        display_version=props.get("display_version"),
        unique_id=props.get("unique_id"),
        core_id=props.get("core_id"),
        service_id=service_id,
        http_port=http_port,
    )


def default_targets() -> list[tuple[str, int]]:
    return [(SOOD_MULTICAST_IP, SOOD_PORT), ("255.255.255.255", SOOD_PORT)]


def send_queries(sock: socket.socket, packet: bytes, targets: Iterable[tuple[str, int]]) -> None:
    """Send one packet per target, rate-limiting large unicast sweeps.

    A discovery sweep can cover a few thousand hosts; a one-millisecond pause every 64
    packets keeps the burst bounded without making a normal LAN scan noticeable.
    """
    for index, (host, port) in enumerate(targets, start=1):
        for _attempt in range(3):
            try:
                sock.sendto(packet, (host, port))
            except ConnectionError:
                # Windows reports a pending ICMP error from an earlier probe on a later
                # sendto, which would silently drop this target's query. Each failed call
                # consumes one error, so retry after a beat that lets a late one land.
                time.sleep(0.001)
                continue
            except OSError:
                pass
            break
        if index % 64 == 0:
            time.sleep(0.001)


def discover(
    timeout: float = 3.0,
    *,
    targets: Sequence[tuple[str, int]] | None = None,
    query_id: str | None = None,
    interfaces: Sequence[str] = (),
) -> list[CoreAnnouncement]:
    """Ask the network for Roon Cores and collect replies until ``timeout``.

    ``interfaces`` holds local IPv4 addresses: the query is also sent to the SOOD
    multicast group once from each, with ``IP_MULTICAST_IF`` set, so a host with several
    networks probes all of them. ``targets`` adds broadcast and unicast addresses.
    """
    packet = encode_query(query_id)
    found: dict[str, CoreAnnouncement] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.bind(("", 0))
        for address in interfaces:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
                sock.sendto(packet, (SOOD_MULTICAST_IP, SOOD_PORT))
            except OSError:
                continue
        send_queries(sock, packet, targets if targets is not None else default_targets())
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(remaining, 0.25))
            try:
                data, source = sock.recvfrom(65535)
            except TimeoutError:
                continue
            except ConnectionError:
                # Windows surfaces an ICMP port-unreachable from an earlier unicast
                # query as WSAECONNRESET on the next recvfrom. It says nothing about
                # the socket: keep listening until the deadline.
                continue
            except OSError:
                break
            announcement = decode_packet(data, source)
            if announcement is None:
                continue
            key = announcement.unique_id or f"{announcement.host}:{announcement.port}"
            found.setdefault(key, announcement)
    return sorted(found.values(), key=lambda core: (core.display_name.casefold(), core.host))


def merge(announcements: Iterable[CoreAnnouncement]) -> list[CoreAnnouncement]:
    """Deduplicate announcements, keeping the first for each unique id."""
    seen: dict[str, CoreAnnouncement] = {}
    for item in announcements:
        seen.setdefault(item.unique_id or f"{item.host}:{item.port}", item)
    return sorted(seen.values(), key=lambda core: (core.display_name.casefold(), core.host))
