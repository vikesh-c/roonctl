"""``roonctl watch``: a long-lived NDJSON stream of real Core events.

One JSON object per line on stdout, flushed as it happens. Human-facing notes go to
stderr so the stream stays machine-readable. SIGINT ends the stream with exit 0.

A watch is the only long-lived command, so it is also the only one that has to tell a
quiet Core from a dead one. It sends the Core's own ping when nothing has arrived for
``keepalive`` seconds, treats two unanswered pings as a lost connection, and (by
default) reconnects with a fresh subscription and snapshot before giving up with exit 3.
"""

from __future__ import annotations

import contextlib
import queue
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from .client import RoonClient
from .errors import RoonctlError, UsageError
from .models import (
    Output,
    QueueItem,
    WatchEvent,
    Zone,
    as_mapping,
    parse_output,
    parse_output_list,
    parse_queue_list,
    parse_seek_update,
    parse_zone,
)
from .moo import MooMessage, Subscription
from .resolve import ResolvedZone, default_zone, resolve_zone

EventSink = Callable[[WatchEvent], None]
# The factory receives the seconds left for the whole replacement handshake.
Reconnect = Callable[[float], RoonClient]


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class WatchOptions:
    zone_query: str | None = None
    include_queue: bool = False
    include_outputs: bool = False
    include_seek: bool = True
    max_events: int | None = None
    duration: float | None = None
    heartbeat: float = 30.0
    keepalive: float = 5.0
    ping_timeout: float = 2.0
    max_misses: int = 2
    reconnect: bool = True
    reconnect_attempts: int = 3
    reconnect_factory: Reconnect | None = None


def _zone_filter(options: WatchOptions, zones: Sequence[Zone]) -> ResolvedZone | None:
    if options.include_outputs and options.zone_query:
        raise UsageError(
            "--outputs streams every output, so it cannot be combined with --zone",
            hint="drop --zone (output events carry their own output_id), or use --queue for one zone",
        )
    if options.zone_query:
        return resolve_zone(zones, options.zone_query)
    if options.include_queue:
        return default_zone(zones, None, None)
    return None


def _zone_events(entries: object, change: str, zone_id: str | None) -> list[WatchEvent]:
    if not isinstance(entries, list):
        return []
    events: list[WatchEvent] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        zone = parse_zone(entry)
        if zone_id is None or zone.get("zone_id") == zone_id:
            events.append(WatchEvent(event="zone", change=change, zone=zone))
    return events


def _seek_events(entries: object, zone_id: str | None) -> list[WatchEvent]:
    if not isinstance(entries, list):
        return []
    events: list[WatchEvent] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        update = parse_seek_update(entry)
        if zone_id is not None and update.get("zone_id") != zone_id:
            continue
        events.append(
            WatchEvent(
                event="seek",
                zone_id=update.get("zone_id"),
                seek_position=update.get("seek_position"),
                queue_time_remaining=update.get("queue_time_remaining"),
            )
        )
    return events


def _removed_events(entries: object, zone_id: str | None) -> list[WatchEvent]:
    if not isinstance(entries, list):
        return []
    return [
        WatchEvent(event="zone_removed", zone_id=removed)
        for removed in entries
        if isinstance(removed, str) and (zone_id is None or removed == zone_id)
    ]


def _emit_changed(body: object, zone_id: str | None, include_seek: bool) -> list[WatchEvent]:
    mapping = as_mapping(body, "zone change event")
    events = _zone_events(mapping.get("zones"), "added", zone_id)
    events.extend(_zone_events(mapping.get("zones_added"), "added", zone_id))
    events.extend(_zone_events(mapping.get("zones_changed"), "changed", zone_id))
    if include_seek:
        events.extend(_seek_events(mapping.get("zones_seek_changed"), zone_id))
    events.extend(_removed_events(mapping.get("zones_removed"), zone_id))
    return events


def _emit_outputs(body: object) -> list[WatchEvent]:
    mapping = as_mapping(body, "output change event")
    events: list[WatchEvent] = []
    for key, entries in mapping.items():
        if not isinstance(entries, list):
            continue
        if key in {"outputs", "outputs_added"}:
            events.extend(
                WatchEvent(event="output", change="added", output=parse_output(entry, "output event"))
                for entry in entries
            )
        elif key == "outputs_changed":
            events.extend(
                WatchEvent(event="output", change="changed", output=parse_output(entry, "output event"))
                for entry in entries
            )
        elif key == "outputs_removed":
            events.extend(
                WatchEvent(event="output_removed", output_id=removed) for removed in entries if isinstance(removed, str)
            )
    return events


class _Stream:
    """The one output stream, shared by the first connection and any reconnect."""

    def __init__(self, options: WatchOptions, emit: EventSink) -> None:
        self.options = options
        self.emit = emit
        self.count = 0
        self.stopped = threading.Event()
        self.reason = "signal"
        self.failure: RoonctlError | None = None
        self.deadline = time.monotonic() + options.duration if options.duration else None

    def send(self, event: WatchEvent) -> None:
        if self.stopped.is_set():
            return
        event.setdefault("ts", timestamp())
        self.emit(event)
        self.count += 1
        if self.options.max_events is not None and self.count >= self.options.max_events:
            self.stop("max_events")

    def stop(self, reason: str, failure: RoonctlError | None = None) -> None:
        self.reason = reason
        if failure is not None:
            self.failure = failure
        self.stopped.set()

    def resume(self) -> None:
        """Clear a connection loss so a reconnected session can stream again."""
        self.reason = "signal"
        self.failure = None
        self.stopped.clear()

    def finish(self) -> int:
        """Emit the end event, then fail loudly if an error stopped the stream."""
        self.emit({"event": "end", "events": self.count, "reason": self.reason, "ts": timestamp()})
        failure = self.failure
        if failure is not None:
            raise failure
        return 3 if self.reason == "connection_lost" else 0


class WatchSession:
    """One connection's subscriptions, snapshot and event pump."""

    def __init__(self, client: RoonClient, options: WatchOptions, stream: _Stream) -> None:
        self.client = client
        self.options = options
        self.stream = stream
        self.events: queue.Queue[WatchEvent] = queue.Queue()
        self.zones: list[Zone] = []
        self.selected: ResolvedZone | None = None
        self.zone_id: str | None = None
        self.queue_items: list[QueueItem] = []
        self.output_items: list[Output] = []
        self._subscriptions: list[Subscription] = []
        self._misses = 0
        self._last_ping_at = 0.0
        self._next_heartbeat = time.monotonic() + options.heartbeat if options.heartbeat > 0 else None
        self._started_at = time.monotonic()

    # -- setup --------------------------------------------------------------

    def start(self) -> None:
        self.zones = self.client.zones()
        self.selected = _zone_filter(self.options, self.zones)
        self.zone_id = self.selected.zone_id if self.selected is not None else None
        self._subscribe_zones()
        if self.options.include_outputs:
            self._subscribe_outputs()
        if self.options.include_queue:
            if self.selected is None:
                raise UsageError("--queue needs a zone", hint="pass --zone NAME")
            self._subscribe_queue(self.selected.zone_id)
        self.stream.send(
            WatchEvent(
                event="snapshot",
                zone_id=self.zone_id,
                zones=[zone for zone in self.zones if self.zone_id is None or zone.get("zone_id") == self.zone_id],
                queue_items=self.queue_items,
                outputs=self.output_items,
            )
        )
        # The handshake budget ends with the snapshot; a healthy stream is unbounded.
        self.client.conn.set_deadline(None)

    def _subscribe_zones(self) -> None:
        self._subscriptions.append(self.client.transport.subscribe_zones(self._zone_handler))

    def _subscribe_outputs(self) -> None:
        subscription = self.client.transport.subscribe_outputs(self._output_handler)
        self._subscriptions.append(subscription)
        body = as_mapping(subscription.initial.body, "outputs snapshot")
        raw_outputs = body.get("outputs")
        if isinstance(raw_outputs, list):
            self.output_items = parse_output_list(raw_outputs)

    def _subscribe_queue(self, zone_id: str) -> None:
        subscription = self.client.transport.subscribe_queue(zone_id, 100, self._queue_handler)
        self._subscriptions.append(subscription)
        body = as_mapping(subscription.initial.body, "queue snapshot")
        raw_items = body.get("items")
        if isinstance(raw_items, list):
            self.queue_items = parse_queue_list(raw_items)

    # -- handlers -----------------------------------------------------------

    def _zone_handler(self, message: MooMessage) -> None:
        if message.name == "Changed":
            for event in _emit_changed(message.body, self.zone_id, self.options.include_seek):
                self.events.put(event)
        elif message.name == "Unsubscribed":
            self.stream.stop("unsubscribed")

    def _output_handler(self, message: MooMessage) -> None:
        if message.name == "Changed":
            for event in _emit_outputs(message.body):
                self.events.put(event)
        elif message.name == "Unsubscribed":
            self.stream.stop("unsubscribed")

    def _queue_handler(self, message: MooMessage) -> None:
        if message.name != "Changed":
            return
        body = as_mapping(message.body, "queue change")
        payload = WatchEvent(event="queue", change="changed", zone_id=self.zone_id)
        if "items" in body:
            payload["items"] = parse_queue_list(body["items"])
        if "changes" in body:
            payload["changes"] = parse_queue_list(body["changes"])
        self.events.put(payload)

    # -- pump ---------------------------------------------------------------

    def run(self) -> str:
        previous_int = signal.getsignal(signal.SIGINT)

        def on_sigint(_signum: int, _frame: object) -> None:
            self.stream.stop("signal")

        signal.signal(signal.SIGINT, on_sigint)
        try:
            while not self.stream.stopped.is_set():
                if self.client.conn.closed:
                    # Roon allows one live registration per extension id: another
                    # roonctl process replaces this one and the Core drops the socket.
                    # A handler failure also closes the socket, but with an error the
                    # stream must report instead of calling it a lost link.
                    failure = self.client.conn.failure
                    self.stream.stop("protocol_error" if failure is not None else "connection_lost", failure)
                    break
                if self.stream.deadline is not None and time.monotonic() >= self.stream.deadline:
                    self.stream.stop("duration")
                    break
                if self._keepalive_failed():
                    self.stream.stop("connection_lost")
                    break
                try:
                    event = self.events.get(timeout=self._tick())
                except queue.Empty:
                    self._send_heartbeat_if_due()
                    continue
                self.stream.send(event)
        finally:
            signal.signal(signal.SIGINT, previous_int)
        return self.stream.reason

    def _tick(self) -> float:
        waits = [self.options.heartbeat if self.options.heartbeat > 0 else 0.25]
        if self.options.keepalive > 0:
            waits.append(0.25)
        if self.stream.deadline is not None:
            waits.append(max(0.05, self.stream.deadline - time.monotonic()))
        return max(0.02, min(waits))

    def _send_heartbeat_if_due(self) -> None:
        if self._next_heartbeat is None:
            return
        now = time.monotonic()
        if now < self._next_heartbeat:
            return
        self.stream.send({"event": "heartbeat", "events": self.stream.count})
        self._next_heartbeat = now + self.options.heartbeat

    def _keepalive_failed(self) -> bool:
        """Ping an idle connection; two silent pings mean the Core is gone.

        ``recv`` never fails on a half-open TCP link, so silence is the only signal
        available. Any frame - including another event - resets the miss count.
        """
        if self.options.keepalive <= 0:
            return False
        now = time.monotonic()
        if now - self.client.conn.last_message_at < self.options.keepalive:
            self._misses = 0
            return False
        if now - self._last_ping_at < self.options.keepalive:
            return False
        self._last_ping_at = now
        try:
            self.client.conn.ping(timeout=self.options.ping_timeout)
        except RoonctlError:
            if self.client.conn.closed:
                return True
            self._misses += 1
        else:
            self._misses = 0
        return self._misses >= self.options.max_misses

    def close(self, *, lost: bool = False) -> None:
        while self._subscriptions:
            subscription = self._subscriptions.pop()
            if lost:
                # The Core already stopped answering: an unsubscribe would wait out
                # its 2 s reply timeout on a dead link. Closing the socket drops the
                # subscription at the Core anyway.
                continue
            with contextlib.suppress(RoonctlError):
                subscription.close()

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started_at


def _reconnect(stream: _Stream, client: RoonClient, attempts: int, budget: float) -> tuple[RoonClient | None, int]:
    """Try once to replace a dead connection within ``budget`` seconds."""
    factory = stream.options.reconnect_factory
    if factory is None:
        return None, attempts
    # The first attempt is immediate; later ones back off inside half the window, so
    # one slow attempt can never consume the whole handshake budget.
    delay = min(0.25 * 2 ** (attempts - 1), 4.0, budget / 2) if attempts > 1 else 0.0
    if delay:
        time.sleep(delay)
    remaining = budget - delay
    if remaining <= 0:
        return None, attempts
    try:
        replacement = factory(remaining)
    except RoonctlError:
        return None, attempts
    client.close()
    return replacement, attempts


def reconnect_window(options: WatchOptions) -> float:
    """How long the whole replacement handshake may take: one liveness window."""
    return max(options.keepalive + options.ping_timeout, 0.5)


# Measured on the release machine against a loopback fake Core that stops answering
# while holding the socket open: defaults (`keepalive 5`, `ping_timeout 2`) reach exit 3
# in 19.2 s with reconnect and 12.1 s with `--no-reconnect`, which is what the constants
# below predict. The docs quote this number and the suite pins both.
def silent_detection_seconds(options: WatchOptions) -> float:
    """Seconds of silence before the keepalive pings give up, without any reconnect.

    The first ping goes out after ``keepalive`` seconds; each further ping waits at
    least another ``keepalive``, and every unanswered ping costs ``ping_timeout``.
    """
    if options.keepalive <= 0:
        return 0.0  # disabling the keepalive disables silence detection entirely
    step = max(options.keepalive, options.ping_timeout)
    return options.keepalive + (options.max_misses - 1) * step + options.ping_timeout


def silent_exit_seconds(options: WatchOptions, *, reconnect: bool = True) -> float:
    """Time from the last frame of a silent Core to exit 3, including any reconnect."""
    total = silent_detection_seconds(options)
    return total + reconnect_window(options) if reconnect else total


DEFAULT_SILENT_EXIT_SECONDS = silent_exit_seconds(WatchOptions())


def watch(client: RoonClient, options: WatchOptions, emit: EventSink) -> int:
    stream = _Stream(options, emit)
    current = client
    attempts = 0
    try:
        first = True
        while True:
            session = WatchSession(current, options, stream)
            lost = False
            try:
                try:
                    session.start()
                except RoonctlError:
                    lost = True  # a handshake that fails leaves nothing to unsubscribe from
                    if first:
                        raise
                    # A replacement connection that dies during its handshake is a
                    # lost link too: still end the stream, with exit 3.
                    stream.stop("connection_lost")
                    break
                reason = session.run()
                lost = reason == "connection_lost"
            finally:
                session.close(lost=lost)
                first = False
            if reason != "connection_lost":
                break
            # A connection that survived a while is not a flapping Core: its retry
            # budget starts again.
            if session.elapsed > max(10.0, options.keepalive * 2):
                attempts = 0
            replacement: RoonClient | None = None
            deadline = time.monotonic() + reconnect_window(options)
            while options.reconnect and options.reconnect_factory is not None:
                if attempts >= options.reconnect_attempts:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                attempts += 1
                replacement, attempts = _reconnect(stream, current, attempts, remaining)
                if replacement is not None:
                    break
            if replacement is None:
                break
            current = replacement
            stream.resume()
    finally:
        current.close()
    return stream.finish()
