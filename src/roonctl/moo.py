"""MOO/1: the framing Roon speaks over ``ws://<core>:9330/api``.

A message is not JSON on the wire. It is::

    MOO/1 REQUEST com.roonlabs.transport:2/get_zones
    Request-Id: 7
    Content-Length: 2
    Content-Type: application/json

    {}

Responses use ``COMPLETE <name>`` (one final message) and subscriptions use
``CONTINUE <name>`` (zero or more). Content-Length counts UTF-8 bytes, so it is
computed from the encoded body, not from ``len(str)``.

The public surface is :class:`MooConnection`, :class:`MooMessage` and the
``encode_*`` helpers. Everything above this module works in Python objects.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast

import websocket

from .errors import ConnectError, ProtocolError, RoonctlError, RoonTimeout

JSON_CONTENT_TYPE = "application/json"
_MAX_MESSAGE_BYTES = 16 * 1024 * 1024
# A broken stream stops at its first failure; the cap only keeps a long-lived
# connection from accumulating one string per bad frame if a caller keeps it open.
_MAX_PROTOCOL_ERRORS = 8

ContinueHandler = Callable[["MooMessage"], None]

# Roon ends a subscription request with ``Subscribed``, usually as a CONTINUE that
# carries the initial snapshot (``subscribe_queue`` does this; there is no COMPLETE).
_SUBSCRIBED = frozenset({"Subscribed"})


class _WebSocket(Protocol):
    """The slice of ``websocket.WebSocket`` this module uses."""

    def send(self, payload: bytes | str, opcode: int = 0x1) -> None: ...

    def recv(self) -> bytes | str: ...

    def settimeout(self, timeout: float | None) -> None: ...

    def close(self, timeout: float | None = None) -> None: ...

    @property
    def connected(self) -> bool: ...


@dataclass(frozen=True)
class MooMessage:
    """One decoded MOO message."""

    verb: str
    name: str
    request_id: int
    body: object | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    service: str | None = None
    method: str | None = None

    @property
    def is_complete(self) -> bool:
        return self.verb == "COMPLETE"

    @property
    def is_success(self) -> bool:
        return self.verb == "COMPLETE" and self.name == "Success"


def _split_head(data: bytes) -> tuple[bytes, bytes]:
    """Split a MOO message at the first blank line, tolerating CRLF."""
    crlf = data.find(b"\r\n\r\n")
    lf = data.find(b"\n\n")
    candidates = [(index, 4) for index in (crlf,) if index >= 0] + [(index, 2) for index in (lf,) if index >= 0]
    if not candidates:
        raise ProtocolError("MOO message has no blank line between headers and body")
    index, width = min(candidates)
    return data[:index], data[index + width :]


def _parse_first_line(first: str) -> tuple[str, str, str | None, str | None]:
    parts = first.split(" ", 2)
    if len(parts) != 3 or not parts[0].startswith("MOO/"):
        raise ProtocolError(f"bad MOO first line: {first!r}")
    verb, rest = parts[1], parts[2]
    if verb != "REQUEST":
        return verb, rest, None, None
    if "/" not in rest:
        raise ProtocolError(f"bad MOO request name: {rest!r}")
    service, method = rest.split("/", 1)
    return verb, rest, service, method


def _parse_headers(lines: list[bytes]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in lines:
        if not line:
            continue
        decoded = line.decode("utf-8", errors="replace")
        key, separator, value = decoded.partition(":")
        if not separator:
            raise ProtocolError(f"bad MOO header line: {decoded!r}")
        headers[key.strip()] = value.strip()
    return headers


def _decode_body(headers: Mapping[str, str], body_bytes: bytes) -> object | None:
    content_type = headers.get("Content-Type", "")
    content_length_raw = headers.get("Content-Length")
    if content_length_raw is None:
        if content_type:
            raise ProtocolError("MOO message has Content-Type but no Content-Length")
        if body_bytes:
            raise ProtocolError("MOO message has bytes after the headers but no Content-Length")
        return None
    try:
        content_length = int(content_length_raw)
    except ValueError as exc:
        raise ProtocolError(f"MOO Content-Length is not an integer: {content_length_raw!r}") from exc
    if content_length < 0 or content_length > _MAX_MESSAGE_BYTES:
        raise ProtocolError(f"MOO Content-Length out of range: {content_length}")
    if len(body_bytes) != content_length:
        raise ProtocolError(
            "MOO body length does not match Content-Length",
            details={"expected": content_length, "got": len(body_bytes)},
        )
    payload = body_bytes
    if not content_type:
        raise ProtocolError("MOO message has Content-Length but no Content-Type")
    if not content_type.lower().startswith(JSON_CONTENT_TYPE):
        return payload
    try:
        decoded: object = json.loads(payload.decode("utf-8"))
        return decoded
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"MOO JSON body is invalid: {exc}") from exc


def parse_message(data: bytes | str) -> MooMessage:
    """Decode one MOO/1 message. Raises :class:`ProtocolError` on bad framing."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > _MAX_MESSAGE_BYTES:
        raise ProtocolError("MOO message is unreasonably large", details={"bytes": len(raw)})
    head, body_bytes = _split_head(raw)
    lines = head.replace(b"\r\n", b"\n").split(b"\n")
    if not lines or not lines[0]:
        raise ProtocolError("MOO message has an empty first line")
    verb, name, service, method = _parse_first_line(lines[0].decode("utf-8", errors="replace"))
    headers = _parse_headers(lines[1:])
    request_id_raw = headers.get("Request-Id")
    if request_id_raw is None:
        raise ProtocolError("MOO message is missing Request-Id")
    try:
        request_id = int(request_id_raw)
    except ValueError as exc:
        raise ProtocolError(f"MOO Request-Id is not an integer: {request_id_raw!r}") from exc
    body = _decode_body(headers, body_bytes)
    return MooMessage(
        verb=verb,
        name=name,
        request_id=request_id,
        body=body,
        headers=headers,
        service=service,
        method=method,
    )


def _encode(verb: str, name: str, request_id: int, body: object | None, content_type: str) -> bytes:
    head = f"MOO/1 {verb} {name}\nRequest-Id: {request_id}\n"
    if body is None:
        return (head + "\n").encode("utf-8")
    if isinstance(body, bytes):
        payload = body
    else:
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    head += f"Content-Length: {len(payload)}\nContent-Type: {content_type}\n\n"
    return head.encode("utf-8") + payload


def encode_request(name: str, request_id: int, body: object | None = None) -> bytes:
    return _encode("REQUEST", name, request_id, body, JSON_CONTENT_TYPE)


def encode_complete(request_id: int, name: str = "Success", body: object | None = None) -> bytes:
    return _encode("COMPLETE", name, request_id, body, JSON_CONTENT_TYPE)


def encode_complete_bytes(request_id: int, payload: bytes, content_type: str) -> bytes:
    """A binary COMPLETE, used by the image service and the test Core."""
    return _encode("COMPLETE", "Success", request_id, payload, content_type)


def encode_continue(request_id: int, name: str, body: object | None = None) -> bytes:
    return _encode("CONTINUE", name, request_id, body, JSON_CONTENT_TYPE)


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    message: MooMessage | None = None
    error: RoonctlError | None = None
    on_continue: ContinueHandler | None = None
    complete_on: frozenset[str] = frozenset()


class Subscription:
    """A live subscription; ``close`` unsubscribes without dropping the connection."""

    def __init__(
        self,
        conn: MooConnection,
        request_id: int,
        service: str,
        method: str,
        subscription_key: int,
        initial: MooMessage,
    ) -> None:
        self._conn = conn
        self.request_id = request_id
        self._service = service
        self._method = method
        self._key = subscription_key
        self.initial = initial

    def close(self) -> None:
        self._conn.unsubscribe(self)


class MooConnection:
    """One WebSocket to one Roon Core, with request/response and subscriptions."""

    def __init__(self, url: str, *, connect_timeout: float = 5.0) -> None:
        self.url = url
        self._lock = threading.Lock()
        self._pending: dict[int, _Pending] = {}
        self._subscriptions: dict[int, ContinueHandler] = {}
        self._next_id = 10
        self._next_subscription_key = 0
        self._closed = threading.Event()
        self._socket_closed = False
        self._socket_lock = threading.Lock()
        self._close_reason: str | None = None
        self._last_message_at = time.monotonic()
        self._deadline: float | None = None
        self.protocol_errors: list[str] = []
        # The first failure that ended the connection, so a long-lived command such
        # as ``watch`` can report why its stream stopped instead of calling every
        # close a lost link.
        self._failure: RoonctlError | None = None
        try:
            raw = websocket.create_connection(url, timeout=connect_timeout, enable_multithread=True)
        except Exception as exc:  # websocket raises several unrelated types
            raise ConnectError(
                f"cannot open {url}: {exc}",
                hint="check the Core host and port; from a container, use the host LAN address",
                details={"url": url},
            ) from exc
        self._ws = cast(_WebSocket, raw)
        self._ws.settimeout(0.5)
        self._reader = threading.Thread(target=self._read_loop, name="roonctl-moo", daemon=True)
        self._reader.start()

    # -- public API ---------------------------------------------------------

    def request(
        self,
        name: str,
        body: object | None = None,
        *,
        timeout: float | None = None,
        on_continue: ContinueHandler | None = None,
        complete_on: Collection[str] = (),
    ) -> MooMessage:
        """Send a request and wait for its COMPLETE message.

        A few Roon requests end with a CONTINUE instead of a COMPLETE (aliases in
        ``complete_on``), so the caller can name the responses that terminate the
        request. Registration is the important one: Roon 2.x answers
        ``registry:1/register`` with ``CONTINUE Registered`` and never follows up
        with a COMPLETE.
        """
        request_id, pending = self._start(name, body, on_continue, frozenset(complete_on))
        return self._wait(request_id, pending, name, timeout)

    def set_deadline(self, deadline: float | None) -> None:
        """Bound every later request on this connection by an absolute monotonic time.

        The watch reconnect handshake uses this so a silent Core cannot stretch the
        replacement beyond one liveness window; a healthy session clears it.
        """
        with self._lock:
            self._deadline = deadline

    def notify(self, name: str, body: object | None = None) -> None:
        """Send a request the Core does not answer (``play_from_here``), without waiting.

        Roon 2.75 sends no COMPLETE and no CONTINUE for ``transport:2/play_from_here``;
        the action still happens. Waiting would turn every successful call into a
        timeout, so this writes the frame and returns. Callers verify with a read.
        """
        if self._closed.is_set():
            raise ConnectError(self._close_reason or "connection is closed", code="connect_closed")
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
            self._send(encode_request(name, request_id, body))

    def subscribe(
        self,
        service: str,
        method: str,
        args: Mapping[str, object],
        handler: ContinueHandler,
        *,
        timeout: float | None = None,
    ) -> Subscription:
        """Subscribe; ``handler`` receives every CONTINUE for this subscription."""
        with self._lock:
            key = self._next_subscription_key
            self._next_subscription_key += 1
        body = dict(args)
        body["subscription_key"] = key
        name = f"{service}/subscribe_{method}"
        request_id, pending = self._start(name, body, None, complete_on=_SUBSCRIBED, subscription_handler=handler)
        message = self._wait(request_id, pending, name, timeout)
        if message.name not in {"Subscribed", "Success"}:
            self._subscriptions.pop(request_id, None)
            raise ProtocolError(f"subscribe {service}/{method} failed: {message.name}")
        return Subscription(self, request_id, service, method, key, message)

    def unsubscribe(self, subscription: Subscription) -> None:
        self._subscriptions.pop(subscription.request_id, None)
        body = {"subscription_key": subscription._key}
        # Closing the socket is enough; a failed tidy-up must not mask success.
        with contextlib.suppress(RoonctlError):
            self.request(f"{subscription._service}/unsubscribe_{subscription._method}", body, timeout=2.0)

    def close(self) -> None:
        # `_fail_all` may already have run in the reader thread (a protocol error or a
        # dropped link). The socket still has to be closed, so this does not return
        # early on `_closed`: that early return leaked one fd per lost connection.
        # The reader is not joined: shutting the socket down wakes it from recv, and a
        # process exiting right after its last command must not wait for it.
        self._fail_all()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    @property
    def close_reason(self) -> str | None:
        return self._close_reason

    @property
    def failure(self) -> RoonctlError | None:
        """The error that ended the connection, if it did not end normally."""
        with self._lock:
            return self._failure

    @property
    def last_message_at(self) -> float:
        """Monotonic time of the last frame received, for liveness checks."""
        with self._lock:
            return self._last_message_at

    def ping(self, *, timeout: float = 2.0) -> None:
        """Send the Core's own ping and wait for its COMPLETE.

        A half-open TCP connection (NAT timeout, host sleep, VPN drop) never makes
        ``recv`` fail, so silence is only detectable by asking the Core to answer.
        """
        self.request("com.roonlabs.ping:1/ping", timeout=timeout)

    # -- internals ----------------------------------------------------------

    def _start(
        self,
        name: str,
        body: object | None,
        on_continue: ContinueHandler | None,
        complete_on: frozenset[str] = frozenset(),
        subscription_handler: ContinueHandler | None = None,
    ) -> tuple[int, _Pending]:
        if self._closed.is_set():
            raise ConnectError(self._close_reason or "connection is closed", code="connect_closed")
        pending = _Pending(on_continue=on_continue, complete_on=complete_on)
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
            self._pending[request_id] = pending
            if subscription_handler is not None:
                # Register before the send so no update can race past the handler.
                self._subscriptions[request_id] = subscription_handler
            self._send(encode_request(name, request_id, body))
        return request_id, pending

    def _wait(self, request_id: int, pending: _Pending, name: str, timeout: float | None) -> MooMessage:
        budget = timeout if timeout is not None else 10.0
        deadline = time.monotonic() + budget
        hard = getattr(self, "_deadline", None)
        if hard is not None:
            deadline = min(deadline, hard)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                with self._lock:
                    self._pending.pop(request_id, None)
                raise RoonTimeout(f"no reply to {name} within {budget:g}s", details={"request": name})
            if pending.event.wait(min(remaining, 0.25)):
                break
            if self._closed.is_set() and pending.message is None and pending.error is None:
                pending.error = ConnectError(self._close_reason or "connection closed", code="connect_closed")
                break
        with self._lock:
            self._pending.pop(request_id, None)
        if pending.error is not None:
            raise pending.error
        if pending.message is None:
            raise ConnectError("connection closed before the Core replied", code="connect_closed")
        return pending.message

    def _send(self, payload: bytes) -> None:
        # Roon expects MOO frames as BINARY WebSocket messages (pyroon sends with
        # opcode 0x2). A TEXT frame is accepted by the socket but the Core never
        # answers it.
        try:
            self._ws.send(payload, 0x2)
        except Exception as exc:
            raise ConnectError(f"cannot write to the Core socket: {exc}", code="connect_closed") from exc

    def _read_loop(self) -> None:
        failure: ProtocolError | None = None
        while not self._closed.is_set():
            try:
                data = self._ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception as exc:
                if not self._closed.is_set():
                    self._close_reason = f"connection lost: {exc}"
                break
            if data in {None, "", b""}:
                if not self._closed.is_set():
                    self._close_reason = "the Core closed the connection"
                break
            self._note_message()
            try:
                message = parse_message(data)
            except ProtocolError as exc:
                # A frame we cannot parse is a broken stream, not a slow reply: the
                # request it belongs to could never be matched, so fail it with the
                # documented protocol error instead of waiting for a timeout.
                with self._lock:
                    if len(self.protocol_errors) < _MAX_PROTOCOL_ERRORS:
                        self.protocol_errors.append(str(exc))
                failure = exc
                self._close_reason = f"malformed frame from the Core: {exc.message}"
                break
            self._dispatch(message)
        self._fail_all(failure)

    def _note_message(self) -> None:
        with self._lock:
            self._last_message_at = time.monotonic()

    def _dispatch(self, message: MooMessage) -> None:
        if message.verb == "REQUEST":
            self._answer_request(message)
        elif message.verb == "CONTINUE":
            self._dispatch_continue(message)
        elif message.verb == "COMPLETE":
            self._dispatch_complete(message)
        # Unknown verbs (Roon log frames) are deliberately ignored.

    def _dispatch_continue(self, message: MooMessage) -> None:
        with self._lock:
            pending = self._pending.get(message.request_id)
        if pending is not None and message.name in pending.complete_on:
            with self._lock:
                self._pending.pop(message.request_id, None)
            pending.message = message
            pending.event.set()
            return
        handler = self._subscriptions.get(message.request_id)
        if handler is not None:
            self._safe_call(handler, message)
            return
        if pending is None:
            return
        if pending.on_continue is not None:
            self._safe_call(pending.on_continue, message)

    def _dispatch_complete(self, message: MooMessage) -> None:
        with self._lock:
            pending = self._pending.get(message.request_id)
        if pending is not None:
            pending.message = message
            pending.event.set()
            return
        if message.name == "Unsubscribed":
            handler = self._subscriptions.pop(message.request_id, None)
        else:
            handler = self._subscriptions.get(message.request_id)
        if handler is not None:
            self._safe_call(handler, message)

    def _answer_request(self, message: MooMessage) -> None:
        if message.service == "com.roonlabs.ping:1" and message.method == "ping":
            self._send_quietly(encode_complete(message.request_id, "Success"))
            return
        error = {"error": f"unknown service: {message.service}"}
        self._send_quietly(encode_complete(message.request_id, "InvalidRequest", error))

    def _send_quietly(self, payload: bytes) -> None:
        # Best effort: a failed pong or error reply must not escape the reader thread.
        with contextlib.suppress(RoonctlError), self._lock:
            self._send(payload)

    def _safe_call(self, handler: ContinueHandler, message: MooMessage) -> None:
        try:
            handler(message)
        except Exception as exc:  # a subscriber must not kill the reader thread
            # A handler bug means the stream is no longer trustworthy: stop the
            # connection with a protocol error so the command fails instead of
            # dropping updates and exiting as if the stream were healthy.
            failure = ProtocolError(
                f"subscription handler failed: {exc}",
                details={"message": message.name, "request_id": message.request_id},
            )
            with self._lock:
                if len(self.protocol_errors) < _MAX_PROTOCOL_ERRORS:
                    self.protocol_errors.append(str(failure))
            self._fail_all(failure)

    def _fail_all(self, failure: RoonctlError | None = None) -> None:
        with self._lock:
            if failure is not None and self._failure is None:
                self._failure = failure
                if self._close_reason is None:
                    self._close_reason = failure.message
        self._closed.set()
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            if item.message is None:
                item.error = failure or ConnectError(self._close_reason or "connection lost", code="connect_closed")
            item.event.set()
        self._close_socket()

    def _close_socket(self) -> None:
        """Drop the socket at once, whoever gets here first (caller or reader).

        Roon never answers WebSocket close frames, so websocket-client's ``close()``
        would send one, block on the send lock the reader holds and then wait out its
        timeout for a reply that never comes. A MOO connection has no server-side
        session to unwind: shutting the TCP socket down sends the FIN that frees the
        Core's registration slot and wakes the reader from ``recv``.
        """
        lock = getattr(self, "_socket_lock", None)
        if lock is None:  # tests build a bare instance without __init__
            self._socket_lock = lock = threading.Lock()
        with lock:
            if getattr(self, "_socket_closed", False):
                return
            raw = getattr(self._ws, "sock", None)
            if raw is not None:
                with contextlib.suppress(Exception):
                    raw.shutdown(socket.SHUT_RDWR)
            shutdown = getattr(self._ws, "shutdown", None)
            if shutdown is not None:
                with contextlib.suppress(Exception):
                    shutdown()
            self._socket_closed = True
