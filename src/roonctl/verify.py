"""Prove a planned action happened by reading the Core back.

A browse selection is a request the Core accepts, not a result: the shared search list
can change under a caller, and a busy Core applies the selection asynchronously. Every
state-changing command that resolved an item from a browse level therefore re-reads the
zone and fails with ``action_not_verified`` when the effect it planned never appears.
``play``/``action`` with ``--search`` and ``play-all`` share this loop and these
assertions, so neither can report success for an action the zone never took.
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Callable, Sequence

from .client import RoonClient
from .errors import RefusedError, RoonctlError, UnsupportedError
from .models import QueueItem, Zone, as_mapping, parse_queue_list
from .moo import MooMessage, Subscription
from .resolve import ResolvedZone, fold_name, resolve_zone

# The Core applies a browse selection asynchronously and a busy Core has taken over two
# seconds, so the window is generous: it only bounds how long a wrong result waits
# before failing.
VERIFY_TIMEOUT = 5.0
VERIFY_POLL = 0.15
QUEUE_WINDOW = 200

# Roon titles an album's browse rows with their track number ("1. Rehab") while the
# zone and queue lines hold the bare title ("Rehab"). Only a digits-then-dot prefix is
# folded, so a real title that merely starts with a number ("1999") is left alone.
TRACK_NUMBER_PREFIX = re.compile(r"^\s*\d+\.\s+")

# A queue subscription reports rows from the now-playing row forward, and Roon's
# ``subscribe_queue`` has no offset: the only way to see past the returned window is
# to ask for a larger one. The zone's ``queue_items_remaining`` is the Core's own
# count of that tail, so it sizes the first request. A reply that fills its window
# means the queue grew between the zone read and the queue read, so double it.
QUEUE_READ_FLOOR = 1000
QUEUE_READ_LIMIT = 100_000

# ``check`` is handed the fresh zone and a queue reader it may call; it returns None
# when the zone shows the planned effect, or a sentence naming what is still missing.
Check = Callable[[Zone, Callable[[], list[str] | None]], str | None]


def zone_now(client: RoonClient, zone_id: str) -> Zone:
    """The live zone object, re-read from the Core."""
    return resolve_zone(client.zones(), zone_id).zone


def queue_snapshot(client: RoonClient, zone_id: str, window: int = QUEUE_WINDOW) -> list[QueueItem]:
    """One queue read on the caller's connection, closed before returning.

    Roon has no request-style queue call, so a snapshot is a subscription whose
    initial ``Subscribed`` body is taken and unsubscribed. The result starts at the
    now-playing item: the queue reports the current item and everything after it.
    """
    subscription = client.transport.subscribe_queue(zone_id, window, lambda _message: None)
    try:
        body = as_mapping(subscription.initial.body, "queue response")
        items = body.get("items")
        return parse_queue_list(items) if isinstance(items, list) else []
    finally:
        subscription.close()


def full_queue(
    client: RoonClient,
    zone: Zone,
    *,
    floor: int = QUEUE_READ_FLOOR,
    limit: int = QUEUE_READ_LIMIT,
) -> list[QueueItem]:
    """Read the whole queue from the now-playing row to the end of the queue.

    ``queue_items_remaining`` is the Core's count of that tail, so the first request
    is sized to it. A reply that fills the requested window may have been cut short
    (a track was added after the zone read), so the window doubles until the reply is
    shorter than the request. The hard limit keeps a bogus or enormous count from
    asking the Core for an unbounded payload; hitting it is reported, never silently
    treated as the end of the queue.
    """
    reported = zone.get("queue_items_remaining")
    expected = reported if isinstance(reported, int) and not isinstance(reported, bool) and reported > 0 else 0
    window = min(max(expected + 1, floor), limit)
    while True:
        items = queue_snapshot(client, str(zone.get("zone_id") or ""), window)
        if len(items) < window:
            return items
        if window >= limit:
            raise UnsupportedError(
                "the zone's queue is larger than roonctl can read for validation",
                code="queue_too_large",
                hint=f"roonctl validates targets against at most {limit} queue rows",
                details={"queue_items_remaining": expected, "read_limit": limit},
            )
        window = min(window * 2, limit)


class QueueReader:
    """One queue subscription for the whole verification window, opened on first use.

    The effect check runs up to 30 times in five seconds; opening a subscription per
    poll would register and unregister 30 times and race the Core's own queue state.
    A check that never reads the queue (volume, mute, pause) therefore opens nothing.
    """

    def __init__(self, client: RoonClient, zone_id: str) -> None:
        self._client = client
        self._zone_id = zone_id
        self._items: list[QueueItem] = []
        self._subscription: Subscription | None = None

    def _ensure_subscribed(self) -> None:
        if self._subscription is not None:
            return
        self._subscription = self._client.transport.subscribe_queue(self._zone_id, QUEUE_WINDOW, self._on_message)
        body = as_mapping(self._subscription.initial.body, "queue response")
        items = body.get("items")
        if isinstance(items, list):
            self._items = parse_queue_list(items)

    def _on_message(self, message: MooMessage) -> None:
        if message.name != "Changed":
            return
        body = as_mapping(message.body, "queue change")
        items = body.get("items")
        if isinstance(items, list):
            self._items = parse_queue_list(items)

    def lines(self) -> list[str]:
        self._ensure_subscribed()
        lines: list[str] = []
        for item in self._items:
            three = item.get("three_line")
            line1 = three.get("line1") if three else None
            lines.append(fold_track_title(str(line1 or "")))
        return lines

    def close(self) -> None:
        if self._subscription is None:
            return
        with contextlib.suppress(RoonctlError):
            self._subscription.close()


def fold_track_title(title: str) -> str:
    """A browse title or zone line folded for comparison, without a track number.

    Roon prefixes an album's track rows with the track number ("1. Rehab") but shows
    the bare title in the zone's now-playing line and the queue, so both sides are
    folded the same way before they are compared.
    """
    return fold_name(TRACK_NUMBER_PREFIX.sub("", title))


def _line1(zone: Zone) -> str:
    return fold_track_title(str(((zone.get("now_playing") or {}).get("three_line") or {}).get("line1") or ""))


def play_shows(zone: Zone, *, title: str, leaf: bool) -> str | None:
    """What a play of ``title`` still lacks: the item for a leaf, else any playback.

    A leaf is a track, so the zone has to name it. A container (an album, an artist)
    only has to start playing: the Core chooses which track comes first.
    """
    line1 = _line1(zone)
    state = str(zone.get("state") or "")
    if leaf:
        return None if fold_track_title(title) == line1 else f"the zone is not playing {title!r}"
    return None if state == "playing" or line1 else "the zone has not started playing"


def queue_grew(zone: Zone, *, before_remaining: int, minimum: int, tolerance: int = 0) -> str | None:
    """What the queue still lacks: at least ``minimum`` more items than before.

    ``tolerance`` rows may be missing: Roon's own queue maintenance trims the front
    of an oversized queue while items are added quickly.
    """
    remaining = int(zone.get("queue_items_remaining") or 0)
    if remaining - before_remaining + tolerance >= minimum:
        return None
    return f"the queue grew by {remaining - before_remaining} of {minimum} items"


def queue_at_least(zone: Zone, *, minimum: int, tolerance: int = 0) -> str | None:
    """What the queue still lacks after a replacing play: at least ``minimum`` items.

    A Play Now replaces the queue, so growth against the old queue says nothing; the
    played item plus everything queued after it must be there. ``tolerance`` rows may
    be missing for the same reason as :func:`queue_grew`: the Core trims an oversized
    queue itself, and that is not the command's failure.
    """
    remaining = int(zone.get("queue_items_remaining") or 0)
    if remaining + tolerance >= minimum:
        return None
    return f"the queue holds {remaining} of {minimum} items"


def queue_holds(lines: Sequence[str] | None, titles: Sequence[str]) -> str | None:
    """The first planned title the readable queue does not hold, if it is complete.

    A queue shorter than the window is the whole queue, so every planned title must be
    in it. A full window (or an unreadable one) can only prove that the queue grew;
    asserting titles there would fail on a healthy long queue.
    """
    if lines is None or len(lines) >= QUEUE_WINDOW:
        return None
    for title in titles:
        folded = fold_track_title(title)
        if folded not in lines:
            return title
    return None


def wait_for_effect(
    client: RoonClient,
    zone: ResolvedZone,
    check: Check,
    *,
    action: str,
    planned: Sequence[str],
    timeout: float | None = None,
    poll: float | None = None,
) -> Zone:
    """Poll the zone until ``check`` holds, then return it; otherwise refuse.

    ``action`` and ``planned`` only shape the failure, which names what the Core
    accepted and what the zone was supposed to show. ``timeout`` and ``poll`` default
    to the module constants when called, so tests can shorten the window.
    """
    window = VERIFY_TIMEOUT if timeout is None else timeout
    interval = VERIFY_POLL if poll is None else poll
    deadline = time.monotonic() + window
    current = zone_now(client, zone.zone_id)
    reader = QueueReader(client, zone.zone_id)
    try:
        while True:
            missing = check(current, reader.lines)
            if missing is None:
                return current
            if time.monotonic() >= deadline:
                break
            time.sleep(interval)
            current = zone_now(client, zone.zone_id)
    finally:
        reader.close()
    shown = ", ".join(repr(title) for title in planned)
    raise RefusedError(
        f"the Core accepted {action!r} but {zone.name!r} does not show {shown}",
        code="action_not_verified",
        hint="re-read the zone with `roonctl now` and the queue with `roonctl queue`",
        details={
            "action": action,
            "planned": list(planned),
            "missing": missing,
            "state": current.get("state"),
            "now_playing": ((current.get("now_playing") or {}).get("three_line") or {}),
            "queue_items_remaining": current.get("queue_items_remaining"),
        },
    )
