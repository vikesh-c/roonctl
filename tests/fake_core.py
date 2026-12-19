"""A scriptable Roon Core for tests: real WebSocket, real MOO/1 framing.

No network access beyond loopback and no real Roon. Tests drive the same client
code paths as production: registry handshake, browse stack, transport calls,
subscriptions and binary image replies.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import re
import socket
import struct
import threading
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from roonctl.moo import MooMessage, encode_complete, encode_complete_bytes, encode_continue

CORE_ID = "core-test-0001"
CORE_NAME = "Test Core"
CORE_VERSION = "2.75 (test)"
TOKEN = "test-token-do-not-print"
IMAGE_BYTES = b"\xff\xd8\xff\xe0fake-jpeg-bytes\xff\xd9"


def zone_title(title: str) -> str:
    """The title Roon shows in a zone or queue: a track's, without its browse number.

    Album track rows are titled "1. Rehab" in a browse list while the zone and queue
    carry "Rehab", which is what a client has to compare against.
    """
    return re.sub(r"^\s*\d+\.\s+", "", title)


def parse_frame(raw: bytes) -> MooMessage:
    """Decode one request frame without using ``roonctl.moo``.

    The fake Core checks the wire independently: a shared encoder/parser pair that
    agrees only with itself must not be able to pass a test. This rejects TEXT
    frames, framing mistakes and a Content-Length that disagrees with the body.
    """
    head, separator, body = raw.partition(b"\n\n")
    if not separator:
        raise ValueError("frame has no blank line between headers and body")
    lines = head.split(b"\n")
    first = lines[0].decode("utf-8")
    parts = first.split(" ", 2)
    if len(parts) != 3 or parts[0] != "MOO/1" or parts[1] != "REQUEST":
        raise ValueError(f"bad MOO request line: {first!r}")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, colon, value = line.decode("utf-8").partition(":")
        if not colon:
            raise ValueError(f"bad header line: {line!r}")
        headers[key.strip().lower()] = value.strip()
    request_id = int(headers["request-id"])
    length_raw = headers.get("content-length")
    if length_raw is None:
        if body:
            raise ValueError("body without Content-Length")
        payload: Any = None
    else:
        length = int(length_raw)
        if length != len(body):
            raise ValueError(f"Content-Length {length} but body has {len(body)} bytes")
        payload = json.loads(body.decode("utf-8")) if length else None
    return MooMessage(verb="REQUEST", name=parts[2], request_id=request_id, body=payload, headers=headers)


def volume(
    value: float, *, minimum: float = 0.0, maximum: float = 100.0, step: float = 1.0, muted: bool = False
) -> dict[str, Any]:
    return {
        "type": "number",
        "min": minimum,
        "max": maximum,
        "value": value,
        "step": step,
        "is_muted": muted,
    }


def living_room() -> dict[str, Any]:
    return {
        "zone_id": "zone-living",
        "display_name": "Zone One",
        "state": "playing",
        "outputs": [
            {
                "output_id": "out-living",
                "zone_id": "zone-living",
                "display_name": "Zone One",
                "state": "playing",
                "can_group_with_output_ids": ["out-office"],
                "volume": volume(42),
            }
        ],
        "seek_position": 42,
        "is_previous_allowed": True,
        "is_next_allowed": True,
        "is_pause_allowed": True,
        "is_play_allowed": False,
        "is_seek_allowed": True,
        "queue_items_remaining": 3,
        "queue_time_remaining": 601,
        "settings": {"loop": "disabled", "shuffle": False, "auto_radio": True},
        "now_playing": {
            "seek_position": 42,
            "length": 562,
            "image_key": "img-kob",
            "three_line": {"line1": "Test Title", "line2": "Test Artist", "line3": "Test Album"},
        },
    }


def office() -> dict[str, Any]:
    return {
        "zone_id": "zone-office",
        "display_name": "Office",
        "state": "stopped",
        "outputs": [
            {
                "output_id": "out-office",
                "zone_id": "zone-office",
                "display_name": "Office",
                "state": "stopped",
                "can_group_with_output_ids": ["out-living"],
                "volume": volume(20),
            }
        ],
        "seek_position": None,
        "queue_items_remaining": 0,
        "queue_time_remaining": 0,
        "settings": {"loop": "disabled", "shuffle": False, "auto_radio": False},
        # A real stopped zone carries explicit nulls, not an empty object.
        "now_playing": {"seek_position": None, "length": None, "image_key": None},
    }


def queue_items() -> list[dict[str, Any]]:
    return [
        {
            "queue_item_id": 11,
            "length": 562,
            "image_key": "img-kob",
            "three_line": {"line1": "Test Title", "line2": "Test Artist", "line3": "Test Album"},
        },
        {
            "queue_item_id": 12,
            "length": 330,
            "image_key": "img-kob",
            "three_line": {"line1": "Test Track Two", "line2": "Test Artist", "line3": "Test Album"},
        },
    ]


_UNSET: Any = object()


def node(
    key: str,
    title: str,
    hint: str = "list",
    *,
    subtitle: str | None = "",
    image_key: Any = _UNSET,
    children: list[dict[str, Any]] | None = None,
    input: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "key": key,
        "title": title,
        "hint": hint,
        "subtitle": subtitle,
        "children": children or [],
        "input": input,
    }
    if image_key is not _UNSET:
        data["image_key"] = image_key
    return data


def _long_tracks() -> list[dict[str, Any]]:
    """A list long enough that its tail sits past the default 2,000-item cap.

    The tracks are action_list items with Play Now, Queue and Add Next, like a real
    track result. The last title carries a non-breaking space, which the resolver
    must fold to a plain space.
    """
    tracks: list[dict[str, Any]] = []
    for index in range(2105):
        title = "We No Speak\xa0Americano" if index == 2104 else f"Track {index:04d}"
        tracks.append(
            node(
                f"long-{index}",
                title,
                "action_list",
                children=[
                    node(f"act-long-{index}-play", "Play Now", "action"),
                    node(f"act-long-{index}-queue", "Queue", "action"),
                    node(f"act-long-{index}-next", "Add Next", "action"),
                ],
            )
        )
    return tracks


LONG_TRACKS = _long_tracks()


@dataclass(frozen=True)
class LibraryFixture:
    """A small, synthetic music library shaped like Roon's browse hierarchies.

    ``tracks`` rows are (title, credits); credits are the comma-separated subtitle Roon
    prints, performers first. ``genres`` rows are (name, subtitle) with Roon's
    "N Artists, M Albums" text.
    """

    tracks: tuple[tuple[str, str], ...]
    albums: tuple[tuple[str, str], ...]
    artists: tuple[str, ...]
    genres: tuple[tuple[str, str], ...] = ()
    composers: int = 0
    playlists: int = 0


def _library_nodes(library: LibraryFixture) -> dict[str, list[dict[str, Any]]]:
    """The browse rows for a fixture library, keyed like ``hierarchy_roots``."""
    tracks = [
        node(f"lib-track-{index}", title, "action_list", subtitle=credits, children=play_actions(f"act-lib-{index}"))
        for index, (title, credits) in enumerate(library.tracks)
    ]
    albums = [
        node(f"lib-album-{index}", title, "list", subtitle=artist, children=play_actions(f"act-album-{index}"))
        for index, (title, artist) in enumerate(library.albums)
    ]
    artists = [
        node(f"lib-artist-{index}", name, "list", subtitle="1 Album") for index, name in enumerate(library.artists)
    ]
    genres = [
        node(f"lib-genre-{index}", name, "list", subtitle=text) for index, (name, text) in enumerate(library.genres)
    ]
    composers = [node(f"lib-composer-{index}", f"Composer {index}", "list") for index in range(library.composers)]
    playlists = [node(f"lib-playlist-{index}", f"Playlist {index}", "list") for index in range(library.playlists)]
    return {
        "tracks": tracks,
        "albums": albums,
        "artists": artists,
        "genres": genres,
        "composers": composers,
        "playlists": playlists,
    }


def browse_tree() -> list[dict[str, Any]]:
    kob_actions = [
        node("act-kob-play", "Play Now", "action"),
        node("act-kob-queue", "Queue", "action"),
        node("act-kob-next", "Add Next", "action"),
        node("act-kob-radio", "Start Radio", "action"),
    ]
    blue_in_green = node(
        "track-big",
        "Blue in Green",
        "action_list",
        subtitle="Test Artist",
        children=[node("act-big-play", "Play Now", "action")],
    )
    return [
        node(
            "library",
            "Library",
            children=[
                node(
                    "albums",
                    "Albums",
                    children=[
                        node(
                            "album-kob",
                            "Test Album",
                            "action_list",
                            subtitle="Test Artist",
                            children=kob_actions,
                        ),
                        node(
                            "album-las",
                            "Live at the Sands",
                            "action_list",
                            subtitle="Frank Sinatra",
                            children=[node("act-las-play", "Play Now", "action")],
                        ),
                    ],
                ),
                node(
                    "artists",
                    "Artists",
                    children=[
                        node(
                            "artist-test",
                            "Test Artist",
                            children=[
                                node(
                                    "artist-album-kob",
                                    "Test Album",
                                    "action_list",
                                    subtitle="Test Artist",
                                    children=kob_actions,
                                )
                            ],
                        )
                    ],
                ),
                node(
                    "playlists",
                    "Playlists",
                    children=[node("playlist-evening", "Evening", children=[blue_in_green])],
                ),
                node(
                    "tracks",
                    "Tracks",
                    children=[
                        node(
                            "track-so-what",
                            "Test Title",
                            "action_list",
                            subtitle="Test Artist",
                            children=[node("act-title-play", "Play Now", "action")],
                        )
                    ],
                ),
                node("long-tracks", "Long Tracks", children=LONG_TRACKS),
                node(
                    "dupes",
                    "Duplicates",
                    children=[
                        node(
                            "dupe-rapper",
                            "Test Dupe",
                            "action_list",
                            subtitle="Test Rapper",
                            children=play_actions("act-dupe-rapper"),
                        ),
                        node(
                            "dupe-singer",
                            "Test Dupe",
                            "action_list",
                            subtitle="Test Singer",
                            children=play_actions("act-dupe-singer"),
                        ),
                        node(
                            "dupe-other",
                            "Not Test Dupe",
                            "action_list",
                            subtitle="Someone Else",
                            children=play_actions("act-dupe-other"),
                        ),
                    ],
                ),
                node(
                    "mixed",
                    "Mixed",
                    children=[
                        node(
                            "mixed-queue",
                            "Has Queue",
                            "action_list",
                            subtitle="Artist One",
                            children=play_actions("act-mixed-queue"),
                        ),
                        node(
                            "mixed-play",
                            "Only Play",
                            "action_list",
                            subtitle="Artist Two",
                            children=[node("act-mixed-play", "Play Now", "action")],
                        ),
                    ],
                ),
                node(
                    "queueonly",
                    "Queue Only",
                    children=[
                        node(
                            "mixed-queue-only",
                            "Queue Only",
                            "action_list",
                            subtitle="Artist Three",
                            children=[node("act-queue-only", "Queue", "action")],
                        ),
                        node(
                            "mixed-has-queue",
                            "Has Queue",
                            "action_list",
                            subtitle="Artist Four",
                            children=play_actions("act-has-queue"),
                        ),
                    ],
                ),
                node(
                    "menu-albums",
                    "Menu Albums",
                    children=[
                        node(
                            "menu-album",
                            "Test Album Menu",
                            "action_list",
                            children=[
                                node(
                                    "menu-album-play",
                                    "Play Album",
                                    "action_list",
                                    children=play_actions("act-menu-album"),
                                ),
                                node(
                                    "menu-album-track",
                                    "Test Menu Track",
                                    "action_list",
                                    children=[node("act-menu-track", "Play Now", "action")],
                                ),
                            ],
                        )
                    ],
                ),
            ],
        ),
        node(
            "radio",
            "Internet Radio",
            children=[node("radio-jazz-fm", "Jazz FM", "action", subtitle="Jazz")],
        ),
    ]


def search_so_what() -> dict[str, Any]:
    """The live shape for a track query: the top hit is the track, and selecting it
    reveals itself as an action_list before the play actions."""
    return node(
        "search-so-what",
        "Test Title",
        "action_list",
        subtitle="Test Artist",
        children=[
            node(
                "search-so-what-self",
                "Test Title",
                "action_list",
                subtitle="Test Artist",
                children=play_actions("act-title-hit"),
            )
        ],
    )


def search_self_ref() -> dict[str, Any]:
    """A search result shaped like the real Core: selecting it reveals itself as an
    action_list, and only selecting that reveals the play actions."""
    return node(
        "search-single",
        "Let Go for Tonight",
        "action_list",
        subtitle="Foxes",
        children=[
            node(
                "search-single-self",
                "Let Go for Tonight",
                "action_list",
                subtitle="Foxes",
                children=[
                    node("act-single-play", "Play Now", "action"),
                    node("act-single-next", "Add Next", "action"),
                    node("act-single-queue", "Queue", "action"),
                    node("act-single-radio", "Start Radio", "action"),
                ],
            )
        ],
    )


def play_actions(prefix: str = "act-kob") -> list[dict[str, Any]]:
    return [
        node(f"{prefix}-play", "Play Now", "action"),
        node(f"{prefix}-queue", "Queue", "action"),
        node(f"{prefix}-next", "Add Next", "action"),
        node(f"{prefix}-radio", "Start Radio", "action"),
    ]


def kob_hit() -> dict[str, Any]:
    """The live shape: the album hit, then the album itself, then Play Album."""
    return node(
        "search-kob",
        "Test Album",
        "list",
        subtitle="Test Artist",
        children=[
            node(
                "search-kob-album",
                "Test Album",
                "list",
                subtitle="Test Artist",
                children=[
                    node("search-kob-play", "Play Album", "action_list", children=play_actions("act-kob")),
                    node(
                        "search-kob-track",
                        "1. Test Title",
                        "action_list",
                        children=[node("act-title-play", "Play Now", "action")],
                    ),
                ],
            )
        ],
    )


def foxes_hit() -> dict[str, Any]:
    """An artist hit whose Play Artist list has no Queue; its album does."""
    return node(
        "search-foxes",
        "Foxes",
        "list",
        subtitle="1 Album",
        children=[
            node(
                "search-foxes-artist",
                "Play Artist",
                "action_list",
                children=[
                    node("act-foxes-shuffle", "Shuffle", "action"),
                    node("act-foxes-radio", "Start Radio", "action"),
                ],
            ),
            node(
                "search-foxes-album",
                "Glorious (Deluxe)",
                "list",
                subtitle="Foxes",
                children=[
                    node("search-foxes-play", "Play Album", "action_list", children=play_actions("act-glorious")),
                    node(
                        "search-foxes-track",
                        "2. Youth",
                        "action_list",
                        children=[node("act-youth-play", "Play Now", "action")],
                    ),
                ],
            ),
        ],
    )


def search_category(title: str, count: int, children: list[dict[str, Any]]) -> dict[str, Any]:
    return node(f"cat-{title.casefold()}", title, "list", subtitle=f"{count} Results", children=children)


def album_result(prefix: str) -> dict[str, Any]:
    return node(
        f"{prefix}-album-hit",
        "Test Album",
        "list",
        subtitle="Test Artist",
        children=play_actions(f"{prefix}-album"),
    )


def foreign_search_roots() -> list[dict[str, Any]]:
    """Another client's search list: our query echoed back, someone else's results.

    Roon serves every client from one Core-wide search engine, so a concurrent search
    can land in the list we receive. This is the shape the defect produced live.
    """
    return [
        node(
            "foreign-hit",
            "Lay Low",
            "action_list",
            subtitle="Lil Skies",
            children=[node("foreign-hit-self", "Lay Low", "action_list", children=play_actions("act-foreign"))],
        ),
        search_category("Albums", 4, [node("foreign-album", "Lay Low", "list", children=play_actions("act-fx"))]),
        search_category(
            "Tracks",
            9,
            [node("foreign-track", "Lay Low", "action_list", children=play_actions("act-fx-track"))],
        ),
    ]


def search_roots(query: str) -> list[dict[str, Any]]:
    """Search results shaped like Roon 2.75: one top hit, then the category lists."""
    folded = query.casefold()
    if "self" in folded or "let go for tonight" in folded:
        return [search_self_ref()]
    if "test title" in folded:
        return [
            search_so_what(),
            search_category("Artists", 3, [node("cat-title-artist", "Test Artist", "list", children=[])]),
            search_category("Albums", 5, [album_result("cat-title")]),
            search_category(
                "Tracks",
                11,
                [
                    node(
                        "cat-title-track",
                        "Test Title",
                        "action_list",
                        children=[
                            node("cat-title-leaf", "Test Title", "action_list", children=play_actions("act-title"))
                        ],
                    )
                ],
            ),
        ]
    if "foxes" in folded:
        return [
            foxes_hit(),
            search_category("Artists", 31, [node("cat-foxes-artist", "Foxes", "list", children=[])]),
            search_category("Albums", 45, [album_result("cat-foxes")]),
            search_category(
                "Tracks",
                39,
                [
                    node(
                        "cat-foxes-track", "Let Go for Tonight", "action_list", children=play_actions("act-foxes-track")
                    )
                ],
            ),
        ]
    return [
        kob_hit(),
        search_category("Artists", 7, [node("cat-kob-artist", "Test Artist", "list", children=[])]),
        search_category("Albums", 30, [album_result("cat-kob")]),
        search_category(
            "Tracks",
            31,
            [
                node(
                    "cat-kob-track",
                    "Test Title",
                    "action_list",
                    children=[
                        node("cat-kob-track-leaf", "Test Title", "action_list", children=play_actions("act-title"))
                    ],
                )
            ],
        ),
    ]


def hierarchy_roots() -> dict[str, list[dict[str, Any]]]:
    tree = browse_tree()
    library = tree[0]
    children = {child["key"]: child["children"] for child in library["children"]}
    return {
        "browse": tree,
        "albums": children["albums"],
        "artists": children["artists"],
        # Roon has no "tracks" hierarchy; tracks live under Explore > Library > Tracks.
        "genres": [node("genre-jazz", "Jazz", children=[])],
        "composers": [node("composer-artist", "Test Artist", children=[])],
        "playlists": children["playlists"],
        "internet_radio": tree[1]["children"],
        "settings": [
            # A settings row carries no artwork and no subtitle in the real Core.
            node("settings-profile", "Profile", "list", subtitle=None, image_key=None),
            node("settings-search", "Search", "list", input=True),
        ],
        "search": search_roots(""),
    }


@dataclass
class _Subscription:
    connection: ServerConnection
    request_id: int
    service: str
    method: str


@dataclass
class _Level:
    """One browse level on a connection's stack: its title and its rows."""

    title: str
    nodes: list[dict[str, Any]]


@dataclass
class FakeRoonCore:
    """A loopback Roon Core with just enough state to test every command."""

    auto_approve: bool = True
    ignore_tokens: bool = False
    token: str = TOKEN
    zones: list[dict[str, Any]] = field(default_factory=lambda: [living_room(), office()])
    silent: set[str] = field(default_factory=set)
    silent_all: bool = False
    next_reply_raw: str | None = None  # send one malformed TEXT reply, to test framing
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    executed: list[str] = field(default_factory=list)
    groups: list[list[str]] = field(default_factory=list)
    connections: set[ServerConnection] = field(default_factory=set)
    subscriptions: list[_Subscription] = field(default_factory=list)
    # A test Core must fail loudly: these are asserted empty by the fixture.
    internal_errors: list[str] = field(default_factory=list)
    protocol_violations: list[str] = field(default_factory=list)
    unknown_requests: list[str] = field(default_factory=list)
    # A Core that accepts play_from_here on the wire but never moves the queue, the
    # behaviour the 0.6.1 defect report saw with a queue position instead of an id.
    ignore_play_from_here: bool = False
    # A busy Core can commit Play Now's queue replacement after later Queue selections
    # have been accepted. With this set, the replacement lands on the next zone or
    # queue read instead, so a client that queues immediately loses those rows.
    defer_play_now: bool = False
    pending_play_now: dict[str, str] | None = None
    host: str = "127.0.0.1"
    port: int = 0
    search_sequences: dict[str, list[list[dict[str, Any]]]] = field(default_factory=dict)
    # Extra rows under Library, for tests that need a level shape no shared tree has.
    extra_library: list[dict[str, Any]] = field(default_factory=list)
    # A whole synthetic library: replaces the Tracks, Albums, Artists, Genres, Composers
    # and Playlists levels with these rows.
    library: LibraryFixture | None = None
    # Registrations to drop by closing the socket, as the Core does to the older of two
    # processes sharing an extension id; the client is expected to retry.
    close_first_registrations: int = 0
    registration_attempts: int = 0
    # Seconds to hold the answer to the Nth registration (1-based), as a Core busy with a
    # fresh handshake does; the fake keeps serving other frames meanwhile.
    registration_stalls: dict[int, float] = field(default_factory=dict)
    # Answer get_image with nothing at all, as Roon does for an unknown image key.
    silent_images: bool = False
    # Accept browse play/queue actions but leave the zone untouched, as a Core that
    # dropped the action does.
    ignore_browse_play: bool = False
    # Roon's Server trims the front of an oversized queue while items are added
    # quickly ("queue got oversized. trimming 1 items from start"). With this set,
    # the add that pushes a zone's queue past ``trim_queue_after`` rows drops
    # ``trim_queue_loss`` rows from the front (never the now-playing row), once per
    # zone: the net effect the 2,572-item run showed, a few rows lost to the Core's
    # own queue maintenance.
    trim_queue_after: int | None = None
    trim_queue_loss: int = 1

    def __post_init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="fake-roon-core", daemon=True)
        # Roon's browse stack is per connection: a list of levels, newest last.
        self._stacks: dict[int, list[_Level]] = {}
        self._searches: dict[str, int] = {}
        self._entered: dict[int, dict[str, Any]] = {}
        # The stack length before the current item's own level was pushed: selecting
        # one of its actions returns the Core to that level, as the real Core does.
        self._entered_from: dict[int, int] = {}
        # Per-zone queue contents, so a queued item is readable back like a real queue.
        self._queues: dict[str, list[dict[str, Any]]] = {}
        # Zones whose oversized-queue trim has already fired, so it fires once each.
        self._trimmed_zones: set[str] = set()

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> FakeRoonCore:
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise RuntimeError("fake Roon Core did not start")
        return self

    def stop(self) -> None:
        self._stop.set()
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._stop.set)
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        async with serve(self._handle, self.host, 0) as server:
            sockets = getattr(server, "sockets", None)
            assert sockets, "websockets server exposed no socket"
            self.port = sockets[0].getsockname()[1]
            self._ready.set()
            await asyncio.to_thread(self._stop.wait)
            server.close()
            await server.wait_closed()

    # -- protocol -----------------------------------------------------------

    async def _handle(self, connection: ServerConnection) -> None:
        self.connections.add(connection)
        try:
            async for raw in connection:
                if isinstance(raw, str):
                    self.protocol_violations.append(f"TEXT frame: {raw[:80]!r}")
                    await connection.close(code=1003, reason="MOO frames must be binary")
                    break
                try:
                    message = parse_frame(bytes(raw))
                except (ValueError, UnicodeDecodeError) as exc:
                    self.protocol_violations.append(f"bad frame: {exc}: {bytes(raw)[:80]!r}")
                    await connection.close(code=1002, reason="bad MOO frame")
                    break
                if self.silent_all:
                    continue
                if self.next_reply_raw is not None:
                    malformed, self.next_reply_raw = self.next_reply_raw, None
                    await connection.send(malformed)
                    continue
                for payload in self._dispatch(connection, message):
                    await connection.send(payload)
        except (ConnectionClosed, ConnectionResetError, BrokenPipeError):
            pass  # the client exiting is expected; anything else is a fake-Core bug
        except Exception as exc:  # stored, then asserted by the fixture
            self.internal_errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            self.connections.discard(connection)
            self.subscriptions = [sub for sub in self.subscriptions if sub.connection is not connection]

    def _dispatch(self, connection: ServerConnection, message: MooMessage) -> list[bytes]:
        name = message.name
        body = message.body if isinstance(message.body, dict) else {}
        request_id = message.request_id
        if name == "com.roonlabs.registry:1/info":
            return [
                encode_complete(
                    request_id,
                    "Success",
                    {
                        "core_id": CORE_ID,
                        "display_name": CORE_NAME,
                        "display_version": CORE_VERSION,
                        "provides_services": [
                            {"name": "com.roonlabs.transport:2"},
                            {"name": "com.roonlabs.browse:1"},
                            {"name": "com.roonlabs.image:1"},
                        ],
                    },
                )
            ]
        if name == "com.roonlabs.registry:1/register":
            return self._registration(connection, request_id, body)
        if name == "com.roonlabs.transport:2/get_zones":
            self._apply_pending_play_now()
            return [encode_complete(request_id, "Success", {"zones": copy.deepcopy(self.zones)})]
        if name == "com.roonlabs.transport:2/get_outputs":
            return [encode_complete(request_id, "Success", {"outputs": self._outputs()})]
        if name == "com.roonlabs.transport:2/subscribe_zones":
            self._apply_pending_play_now()
            self.subscriptions.append(
                _Subscription(connection, request_id, "com.roonlabs.transport:2", "subscribe_zones")
            )
            return [encode_complete(request_id, "Subscribed", {"zones": copy.deepcopy(self.zones)})]
        if name == "com.roonlabs.transport:2/subscribe_queue":
            self._apply_pending_play_now()
            self.subscriptions.append(
                _Subscription(connection, request_id, "com.roonlabs.transport:2", "subscribe_queue")
            )
            # The real Core answers with CONTINUE Subscribed (never COMPLETE); the
            # initial snapshot rides on that CONTINUE. Like the real Core, it reports
            # at most max_item_count rows from the now-playing row forward.
            zone_id = str(body.get("zone_or_output_id") or "")
            items = self._queue_for(zone_id)
            limit = body.get("max_item_count")
            if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
                items = items[:limit]
            return [encode_continue(request_id, "Subscribed", {"items": items})]
        if name == "com.roonlabs.transport:2/subscribe_outputs":
            self.subscriptions.append(
                _Subscription(connection, request_id, "com.roonlabs.transport:2", "subscribe_outputs")
            )
            return [encode_complete(request_id, "Subscribed", {"outputs": self._outputs()})]
        if name == "com.roonlabs.image:1/get_image":
            return self._image(request_id, body)
        if name == "com.roonlabs.browse:1/browse":
            return self._browse(connection, request_id, body)
        if name == "com.roonlabs.browse:1/load":
            return [self._load(connection, request_id, body)]
        if name == "com.roonlabs.ping:1/ping":
            self.calls.append(("ping", body))
            return [encode_complete(request_id, "Success", {})]
        if name.startswith("com.roonlabs.transport:2/"):
            method = name.split("/", 1)[1]
            self.calls.append((method, body))
            refusal = self._apply(method, body)
            if method in self.silent:
                # Roon answers play_from_here with nothing at all; it still acts.
                return []
            if refusal is not None:
                return [encode_complete(request_id, refusal, None)]
            return [encode_complete(request_id, "Success", {"ok": True})]
        self.unknown_requests.append(name)
        return [encode_complete(request_id, "InvalidRequest", {"error": f"unknown request {name}"})]

    def _image(self, request_id: int, body: dict[str, Any]) -> list[bytes]:
        """Answer a get_image request, or stay silent as Roon does for an unknown key."""
        self.calls.append(("get_image", body))
        if self.silent_images:
            return []
        return [encode_complete_bytes(request_id, IMAGE_BYTES, "image/jpeg")]

    def _registration(self, connection: ServerConnection, request_id: int, body: dict[str, Any]) -> list[bytes]:
        """Register, or close the socket as the Core does to the older registration."""
        self.registration_attempts += 1
        if self.close_first_registrations > 0:
            self.close_first_registrations -= 1
            if self._loop is not None:
                task = asyncio.create_task(connection.close(code=1001, reason="registration replaced"))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            return []
        payloads = self._register(request_id, body)
        stall = self.registration_stalls.get(self.registration_attempts)
        if stall is None:
            return payloads
        task = asyncio.create_task(self._send_after(stall, connection, payloads))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return []

    async def _send_after(self, delay: float, connection: ServerConnection, payloads: list[bytes]) -> None:
        await asyncio.sleep(delay)
        for payload in payloads:
            await self._safe_send(connection, payload)

    def _register(self, request_id: int, body: dict[str, Any]) -> list[bytes]:
        """Mirror Roon 2.x: registration is answered with CONTINUE, never COMPLETE."""
        token = None if self.ignore_tokens else body.get("token")
        if token:
            if token == self.token:
                return [encode_continue(request_id, "Registered", self._registered_body())]
            # Roon 2.75 silently re-prompts for an unknown token; keep an error path too.
            return [encode_complete(request_id, "Unauthorized", {"message": "token rejected"})]
        payloads = [
            encode_continue(request_id, "Waiting", {"message": "Please enable roonctl in Settings > Extensions"})
        ]
        if self.auto_approve:
            payloads.append(encode_continue(request_id, "Registered", self._registered_body()))
        return payloads

    def _registered_body(self) -> dict[str, Any]:
        return {
            "core_id": CORE_ID,
            "display_name": CORE_NAME,
            "display_version": CORE_VERSION,
            "token": self.token,
        }

    # -- state --------------------------------------------------------------

    def _outputs(self) -> list[dict[str, Any]]:
        outputs: list[dict[str, Any]] = []
        for zone in self.zones:
            outputs.extend(copy.deepcopy(zone.get("outputs", [])))
        return outputs

    def zone(self, zone_id: str) -> dict[str, Any]:
        for zone in self.zones:
            if zone["zone_id"] == zone_id:
                return zone
        raise KeyError(zone_id)

    def queue_titles(self, zone_id: str) -> list[str]:
        """The titles in the zone's queue, in order, as the fake Core holds them."""
        return [str(item["three_line"]["line1"]) for item in self._queue_for(zone_id)]

    def seed_queue(self, zone_id: str, count: int, *, first_id: int = 1000) -> list[int]:
        """Replace a zone's queue with ``count`` rows and return their queue_item_ids.

        ``queue_items_remaining`` is the Core's count of the tail from the now-playing
        row forward, so the zone and the queue stay consistent the way a real Core
        keeps them.
        """
        entries = [
            {
                "queue_item_id": first_id + index,
                "length": 200,
                "image_key": "",
                "two_line": {"line1": f"Track {index + 1}", "line2": "Test Artist"},
                "three_line": {"line1": f"Track {index + 1}", "line2": "Test Artist", "line3": "Test Album"},
            }
            for index in range(count)
        ]
        self._queues[zone_id] = entries
        self.zone(zone_id)["queue_items_remaining"] = count
        return [int(entry["queue_item_id"]) for entry in entries]

    def _output(self, output_id: str) -> dict[str, Any] | None:
        for zone in self.zones:
            for output in zone.get("outputs", []):
                if output["output_id"] == output_id:
                    return output
        return None

    def _apply(self, method: str, body: dict[str, Any]) -> str | None:
        """Apply a transport call; return the Core's refusal name, or None."""
        if method == "control":
            self._apply_control(body)
        elif method == "change_settings":
            self._apply_settings(body)
        elif method == "seek":
            self._apply_seek(body)
        elif method == "change_volume":
            return self._apply_volume(body)
        elif method in {"mute", "mute_all"}:
            return self._apply_mute(method, body)
        elif method in {"group_outputs", "ungroup_outputs"}:
            return self._apply_group(method, body)
        elif method == "play_from_here":
            return self._apply_play_from_here(body)
        return None

    def _apply_control(self, body: dict[str, Any]) -> None:
        zone_id = body.get("zone_or_output_id") or body.get("output_id")
        if not zone_id:
            return
        state = {"play": "playing", "pause": "paused", "playpause": "playing", "stop": "stopped"}.get(
            str(body.get("control"))
        )
        if state:
            self.zone(str(zone_id))["state"] = state

    def _apply_settings(self, body: dict[str, Any]) -> None:
        zone_id = body.get("zone_or_output_id") or body.get("output_id")
        if not zone_id:
            return
        settings = self.zone(str(zone_id)).setdefault("settings", {})
        for key in ("shuffle", "loop", "auto_radio"):
            if key not in body:
                continue
            if key == "loop" and body[key] == "next":
                # Roon 2.75 reads "next" as "advance one mode", not as a mode to set,
                # and never reports a ``next`` state.
                cycle = {"disabled": "loop", "loop": "loop_one", "loop_one": "disabled"}
                settings[key] = cycle.get(str(settings.get(key) or "disabled"), "loop")
            else:
                settings[key] = body[key]

    def _apply_seek(self, body: dict[str, Any]) -> None:
        zone_id = body.get("zone_or_output_id") or body.get("output_id")
        if not zone_id:
            return
        seconds = float(body.get("seconds") or 0)
        zone = self.zone(str(zone_id))
        current = int(zone.get("seek_position") or 0)
        zone["seek_position"] = max(0, current + int(seconds) if body.get("how") == "relative" else int(seconds))

    def _apply_volume(self, body: dict[str, Any]) -> str | None:
        output = self._output(str(body.get("output_id")))
        if output is None:
            return "InvalidOutput"
        how = body.get("how")
        value = float(body.get("value") or 0)
        current = float(output["volume"].get("value") or 0)
        if how == "absolute":
            output["volume"]["value"] = value
        elif how in {"relative", "relative_step"}:
            output["volume"]["value"] = max(0.0, min(100.0, current + value))
        return None

    def _apply_mute(self, method: str, body: dict[str, Any]) -> str | None:
        how = body.get("how")
        if how not in {"mute", "unmute"}:
            # Roon's transport:2 mute takes "mute" | "unmute" per output.
            return "InvalidHow"
        if method == "mute":
            targets = [self._output(str(body.get("output_id")))]
        else:
            targets = [output for zone in self.zones for output in zone.get("outputs", [])]
        for output in targets:
            if output is None:
                return "InvalidOutput"
            if "volume" in output:
                output["volume"]["is_muted"] = how == "mute"
        return None

    def _apply_group(self, method: str, body: dict[str, Any]) -> str | None:
        ids = [str(value) for value in body.get("output_ids") or []]
        outputs = {str(output["output_id"]): output for output in self._outputs()}
        if len(ids) < 2 or not set(ids) <= set(outputs):
            return "InvalidRequest"
        if method == "group_outputs":
            for output_id in ids:
                allowed = set(outputs[output_id].get("can_group_with_output_ids") or [])
                if not (set(ids) - {output_id}) <= allowed:
                    return "NotSupported"
            self.groups.append(list(ids))
        elif list(ids) in self.groups:
            self.groups.remove(list(ids))
        return None

    def _apply_play_from_here(self, body: dict[str, Any]) -> str | None:
        """Jump the zone's queue to an item: the new now-playing row is that item.

        Roon reports the queue from the current item forward, so the jumped-to item
        becomes the first entry and ``queue_items_remaining`` is what is left.
        """
        if self.ignore_play_from_here:
            return None
        zone_id = str(body.get("zone_or_output_id") or "")
        try:
            zone = self.zone(zone_id)
        except KeyError:
            return None
        entries = self._queue_for(zone_id)
        index = next(
            (position for position, item in enumerate(entries) if item["queue_item_id"] == body.get("queue_item_id")),
            None,
        )
        if index is None:
            return None
        chosen = entries[index]
        zone["state"] = "playing"
        zone["seek_position"] = 0
        zone["now_playing"] = {
            "seek_position": 0,
            "length": chosen.get("length"),
            "image_key": chosen.get("image_key"),
            **{key: copy.deepcopy(chosen[key]) for key in ("one_line", "two_line", "three_line") if key in chosen},
        }
        del entries[:index]
        zone["queue_items_remaining"] = len(entries)
        return None

    # -- browse -------------------------------------------------------------

    def _stack(self, connection: ServerConnection) -> list[_Level]:
        return self._stacks.setdefault(id(connection), [_Level("Browse", browse_tree())])

    def _level(self, connection: ServerConnection) -> _Level:
        return self._stack(connection)[-1]

    def _list_reply(self, request_id: int, level: list[dict[str, Any]], title: str, *, level_number: int) -> bytes:
        return encode_complete(
            request_id,
            "Success",
            {"action": "list", "list": {"title": title, "count": len(level), "level": level_number}},
        )

    def roots(self) -> dict[str, list[dict[str, Any]]]:
        """The browse roots, with any per-test Library rows appended."""
        roots = hierarchy_roots()
        if self.library is not None:
            self._apply_library(roots, self.library)
        if self.extra_library:
            library = roots["browse"][0]
            library["children"] = [*library["children"], *copy.deepcopy(self.extra_library)]
        return roots

    @staticmethod
    def _apply_library(roots: dict[str, list[dict[str, Any]]], library: LibraryFixture) -> None:
        rows = _library_nodes(library)
        for child in roots["browse"][0]["children"]:
            if child["key"] in {"tracks", "albums", "artists", "playlists"}:
                child["children"] = rows[child["key"]]
        for hierarchy in ("albums", "artists", "genres", "composers", "playlists"):
            roots[hierarchy] = rows[hierarchy]

    def _browse(self, connection: ServerConnection, request_id: int, body: dict[str, Any]) -> list[bytes]:
        hierarchy = str(body.get("hierarchy") or "browse")
        # The real Core refuses an unknown hierarchy instead of falling back.
        if hierarchy not in self.roots():
            return [encode_complete(request_id, "InvalidHierarchy", None)]
        stack = self._stack(connection)
        if body.get("input"):
            text = str(body["input"])
            if body.get("item_key"):
                key = str(body["item_key"])
                target = self._find(key, stack[-1].nodes) or self._find(key, self.roots().get(hierarchy, browse_tree()))
                if target is None:
                    return [
                        encode_complete(
                            request_id, "Success", {"action": "message", "is_error": True, "message": "no such item"}
                        )
                    ]
                self.calls.append(("browse_input", {"item_key": key, "input": text}))
                results = [node("typed-result", f"Result: {text}", "action_list", children=play_actions("act-typed"))]
                stack.append(_Level(f"Results for {text}", results))
                return [self._list_reply(request_id, results, f"Results for {text}", level_number=len(stack) - 1)]
            self.calls.append(("search", {"query": text}))
            root = self._search_root(text)
            stack[:] = [_Level(f"Search: {text}", root)]
            return [self._list_reply(request_id, root, f"Search: {text}", level_number=1)]
        if body.get("pop_all"):
            root = self.roots().get(hierarchy, browse_tree())
            stack[:] = [_Level(hierarchy.title(), root)]
            return [self._list_reply(request_id, root, hierarchy.title(), level_number=0)]
        if body.get("pop_levels"):
            for _ in range(int(body["pop_levels"])):
                if len(stack) > 1:
                    stack.pop()
            level = stack[-1]
            return [self._list_reply(request_id, level.nodes, level.title, level_number=len(stack) - 1)]
        if body.get("item_key"):
            key = str(body["item_key"])
            # Roon resolves item keys against the live stack; the root fallback keeps
            # --item-key usable for a key the caller read on an earlier connection.
            target = self._find(key, stack[-1].nodes) or self._find(key, self.roots().get(hierarchy, browse_tree()))
            if target is None:
                return [
                    encode_complete(
                        request_id, "Success", {"action": "message", "is_error": True, "message": "no such item"}
                    )
                ]
            if target["hint"] == "action":
                self.executed.append(target["title"])
                self.calls.append(("select_action", {"title": target["title"], "key": target["key"]}))
                self._apply_browse_action(body, target["title"], self._entered.get(id(connection), target))
                # The real Core drops back to the list the item came from once an action
                # runs, so sibling item keys stay valid for the next selection.
                del stack[self._entered_from.get(id(connection), len(stack)) :]
                return [
                    encode_complete(
                        request_id,
                        "Success",
                        {"action": "message", "is_error": False, "message": f"{target['title']} selected"},
                    )
                ]
            self._entered[id(connection)] = target
            self._entered_from[id(connection)] = len(stack)
            stack.append(_Level(str(target["title"]), target["children"]))
            return [
                encode_complete(
                    request_id,
                    "Success",
                    {
                        "action": "list",
                        "list": {"title": target["title"], "count": len(target["children"]), "level": len(stack) - 1},
                    },
                )
            ]
        root = self.roots().get(hierarchy, browse_tree())
        stack[:] = [_Level(hierarchy.title(), root)]
        return [self._list_reply(request_id, root, hierarchy.title(), level_number=0)]

    def _search_root(self, text: str) -> list[dict[str, Any]]:
        """The next scripted result list for this query, or the default shape."""
        scripted = self.search_sequences.get(text.casefold())
        if not scripted:
            return search_roots(text)
        seen = self._searches.get(text.casefold(), 0)
        self._searches[text.casefold()] = seen + 1
        return copy.deepcopy(scripted[min(seen, len(scripted) - 1)])

    def _queue_for(self, zone_id: str) -> list[dict[str, Any]]:
        """The zone's queue, seeded with the fixture the old tests expect."""
        return self._queues.setdefault(zone_id, copy.deepcopy(queue_items()))

    def _apply_pending_play_now(self) -> None:
        """Commit a deferred Play Now: the zone's queue becomes just that item."""
        pending = self.pending_play_now
        if pending is None:
            return
        self.pending_play_now = None
        zone_id = pending["zone_id"]
        zone = next((candidate for candidate in self.zones if candidate["zone_id"] == zone_id), None)
        if zone is None:
            return
        three_line = {"line1": pending["title"], "line2": pending["subtitle"], "line3": ""}
        entries = self._queue_for(zone_id)
        entries[:] = [
            {"queue_item_id": 100, "length": 200, "image_key": "", "three_line": three_line},
        ]
        zone["queue_items_remaining"] = 1
        zone["state"] = "playing"
        zone["now_playing"] = {"three_line": dict(three_line)}

    def _apply_browse_action(self, body: dict[str, Any], action: str, item: dict[str, Any]) -> None:
        """Model the zone effect of a search action, so a client can verify it."""
        zone_id = body.get("zone_or_output_id")
        if not isinstance(zone_id, str):
            return
        zone = next((candidate for candidate in self.zones if candidate["zone_id"] == zone_id), None)
        if zone is None:
            return
        folded = action.casefold()
        title = zone_title(str(item.get("title") or ""))
        subtitle = str(item.get("subtitle") or "")
        starts_playback = folded.startswith("play") or "radio" in folded or folded in {"queue", "add next"}
        if self.ignore_browse_play and starts_playback:
            return
        if self.defer_play_now and folded == "play now":
            self.pending_play_now = {"zone_id": zone_id, "title": title, "subtitle": subtitle}
            return
        if folded.startswith("play") or "radio" in folded:
            zone["state"] = "playing"
            zone["now_playing"] = {
                "three_line": {"line1": title, "line2": subtitle, "line3": ""},
            }
        if folded in {"queue", "add next"} or folded.startswith("play"):
            entries = self._queue_for(str(zone_id))
            entry = {
                "queue_item_id": 100 + len(entries),
                "length": 200,
                "image_key": "",
                "three_line": {"line1": title, "line2": subtitle, "line3": ""},
            }
            if folded == "play now":
                # Roon replaces the queue on Play Now; it does not append to it.
                entries[:] = [entry]
                zone["queue_items_remaining"] = 1
            else:
                entries.append(entry)
                zone["queue_items_remaining"] = int(zone.get("queue_items_remaining") or 0) + 1
                self._trim_oversized_queue(zone_id, entries, zone)

    def _trim_oversized_queue(self, zone_id: str, entries: list[dict[str, Any]], zone: dict[str, Any]) -> None:
        """Drop rows from the front of a queue that just grew past the trim point.

        Roon's own queue maintenance does this while adds arrive quickly; the
        now-playing row stays, and each zone trims once.
        """
        after = self.trim_queue_after
        if after is None or zone_id in self._trimmed_zones or len(entries) <= after:
            return
        self._trimmed_zones.add(zone_id)
        for _ in range(self.trim_queue_loss):
            if len(entries) <= 1:
                break
            entries.pop(1)
        zone["queue_items_remaining"] = len(entries)

    def _load(self, connection: ServerConnection, request_id: int, body: dict[str, Any]) -> bytes:
        level = self._level(connection)
        offset = int(body.get("offset") or 0)
        count = int(body.get("count") or 100)
        page = level.nodes[offset : offset + count]
        items = [
            {
                "title": item["title"],
                "subtitle": item.get("subtitle", ""),
                "item_key": item["key"],
                "hint": item["hint"],
                **({"image_key": item["image_key"]} if "image_key" in item else {}),
                **({"input_prompt": {"prompt": "Search"}} if item.get("input") else {}),
            }
            for item in page
        ]
        return encode_complete(
            request_id,
            "Success",
            {
                "offset": offset,
                "items": items,
                "list": {"title": level.title, "count": len(level.nodes), "level": len(self._stack(connection)) - 1},
            },
        )

    def _find(self, key: str, nodes: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in nodes:
            if item["key"] == key:
                return item
            found = self._find(key, item.get("children", []))
            if found is not None:
                return found
        return None

    # -- events -------------------------------------------------------------

    async def _safe_send(self, connection: ServerConnection, payload: bytes) -> None:
        """Broadcast without noise: a dropped client is expected, not a Core bug."""
        try:
            await connection.send(payload)
        except Exception:
            self.connections.discard(connection)

    def go_silent(self) -> None:
        """Stop answering anything while holding every socket open, like a half-open TCP link."""
        self.silent_all = True

    def wake(self) -> None:
        self.silent_all = False

    def emit_zone_change(self, zone: dict[str, Any] | None = None) -> None:
        if self._loop is None:
            return

        def broadcast() -> None:
            for sub in [item for item in self.subscriptions if item.method == "subscribe_zones"]:
                task = asyncio.create_task(
                    self._safe_send(
                        sub.connection,
                        encode_continue(
                            sub.request_id, "Changed", {"zones_changed": [copy.deepcopy(zone or self.zones[0])]}
                        ),
                    )
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        self._loop.call_soon_threadsafe(broadcast)

    def emit_output_change(self, output: dict[str, Any] | None = None) -> None:
        """Push an outputs_changed event to every output subscriber."""
        if self._loop is None:
            return

        def broadcast() -> None:
            for sub in [item for item in self.subscriptions if item.method == "subscribe_outputs"]:
                task = asyncio.create_task(
                    self._safe_send(
                        sub.connection,
                        encode_continue(
                            sub.request_id,
                            "Changed",
                            {"outputs_changed": [copy.deepcopy(output or self._outputs()[0])]},
                        ),
                    )
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        self._loop.call_soon_threadsafe(broadcast)

    def drop_connections(self) -> None:
        """Close every client socket, as the Core does when a new instance registers."""
        if self._loop is None:
            return

        def close_all() -> None:
            for connection in list(self.connections):
                task = asyncio.create_task(connection.close())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        self._loop.call_soon_threadsafe(close_all)

    def send_raw(self, text: str) -> None:
        """Send a non-MOO frame so the client's protocol-error path can be tested."""
        if self._loop is None:
            return

        def broadcast() -> None:
            for connection in list(self.connections):
                task = asyncio.create_task(connection.send(text))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        self._loop.call_soon_threadsafe(broadcast)


def _ws_frame(opcode: int, payload: bytes) -> bytes:
    """One unmasked server-to-client WebSocket frame."""
    head = bytes([0x80 | opcode])
    if len(payload) < 126:
        head += bytes([len(payload)])
    elif len(payload) < 65536:
        head += b"\x7e" + struct.pack("!H", len(payload))
    else:
        head += b"\x7f" + struct.pack("!Q", len(payload))
    return head + payload


def _pop_client_frame(buffer: bytes) -> tuple[int, bytes, bytes] | None:
    """Decode one masked client frame; ``None`` until the whole frame has arrived."""
    if len(buffer) < 2:
        return None
    first, second = buffer[0], buffer[1]
    if not second & 0x80:
        raise ValueError("client WebSocket frames must be masked")
    length = second & 0x7F
    offset = 2
    if length == 126:
        if len(buffer) < 4:
            return None
        length = struct.unpack("!H", buffer[2:4])[0]
        offset = 4
    elif length == 127:
        if len(buffer) < 10:
            return None
        length = struct.unpack("!Q", buffer[2:10])[0]
        offset = 10
    if len(buffer) < offset + 4 + length:
        return None
    mask = buffer[offset : offset + 4]
    masked = buffer[offset + 4 : offset + 4 + length]
    payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(masked))
    return first & 0x0F, payload, buffer[offset + 4 + length :]


class CloseSilentCore:
    """A raw WebSocket Core that ignores close frames, as Roon does.

    The scripted FakeRoonCore runs on the ``websockets`` library, whose server answers
    every close frame. Roon never does: a client that waits for that reply pays for a
    timeout that can never arrive. This server does the WebSocket handshake and the
    MOO ping by hand, records every close frame and answers none, keeping the TCP
    socket open until the client drops it.
    """

    def __init__(self) -> None:
        self.host = "127.0.0.1"
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, 0))
        listener.listen(4)
        listener.settimeout(0.05)
        self.port = int(listener.getsockname()[1])
        self._listener = listener
        self._stop = threading.Event()
        self.close_frames = 0
        self.requests: list[str] = []
        self._thread = threading.Thread(target=self._serve, name="close-silent-core", daemon=True)

    def start(self) -> CloseSilentCore:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
        self._listener.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(0.05)
                try:
                    leftover = self._handshake(conn)
                    self._talk(conn, leftover)
                except (OSError, EOFError, ValueError):
                    continue

    def _handshake(self, conn: socket.socket) -> bytes:
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("client closed during the WebSocket handshake")
            request += chunk
        head, _, leftover = request.partition(b"\r\n\r\n")
        key = b""
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"sec-websocket-key":
                key = value.strip()
        if not key:
            raise ValueError("WebSocket handshake has no Sec-WebSocket-Key")
        # SHA-1 is what the WebSocket handshake (RFC 6455) specifies for the accept key.
        digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()  # noqa: S324
        conn.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\n"
            b"Connection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + base64.b64encode(digest) + b"\r\n\r\n"
        )
        return leftover

    def _talk(self, conn: socket.socket, buffer: bytes) -> None:
        while not self._stop.is_set():
            while (frame := _pop_client_frame(buffer)) is not None:
                opcode, payload, buffer = frame
                if opcode == 0x8:
                    self.close_frames += 1
                    continue  # Roon never answers a close frame; the TCP socket stays up
                if opcode == 0x9:
                    conn.sendall(_ws_frame(0xA, payload))
                    continue
                if opcode not in (0x1, 0x2):
                    continue
                message = parse_frame(payload)
                self.requests.append(message.name)
                if message.name == "com.roonlabs.ping:1/ping":
                    reply = encode_complete(message.request_id, "Success", {})
                    conn.sendall(_ws_frame(0x2, reply))
            try:
                chunk = conn.recv(65536)
            except TimeoutError:
                continue
            if not chunk:
                return
            buffer += chunk
