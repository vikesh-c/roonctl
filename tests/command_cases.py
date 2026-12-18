"""One real CLI invocation per command, against the fake Core.

Shared by the schema-drift test (which validates every output against its published
schema) and the golden test (which compares every output byte-for-byte with the
committed capture, so a refactor cannot change what a caller sees).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager

from .demo_library import DEMO_LIBRARY
from .fake_core import FakeRoonCore

TRACKS = ["Library", "Long Tracks", "--match-title", "Track 210"]

CASES: dict[str, list[list[str]]] = {
    "discover": [["discover", "--wait", "0.2"]],
    "pair": [["--dry-run", "pair"]],
    "status": [["status"]],
    "zones": [["zones"]],
    "outputs": [["outputs"]],
    "now": [["now", "--zone", "Office"]],
    "queue": [["queue", "--zone", "Zone One"]],
    "browse": [["browse", "--hierarchy", "settings"]],
    "search": [["search", "test album"]],
    "albums": [["albums"]],
    "artists": [["artists"]],
    "tracks": [["tracks"]],
    "genres": [["genres"]],
    "composers": [["composers"]],
    "playlists": [["playlists"]],
    "internet-radio": [["internet-radio"]],
    "stats": [["stats", "--top", "3"]],
    "radio-now": [["--dry-run", "radio-now", "--zone", "Zone One"]],
    "play": [["--dry-run", "play", "--zone", "Zone One", "--search", "test album"]],
    "play-all": [["--dry-run", "play-all", "--zone", "Zone One", "Library", "Tracks", "--match-title", "Test Title"]],
    "play-radio": [["--dry-run", "play-radio", "--zone", "Zone One", "--search", "test album"]],
    "action": [["--dry-run", "action", "--zone", "Zone One", "--search", "test album", "--action", "Queue"]],
    "seek": [["seek", "--zone", "Zone One", "--to", "90"]],
    "shuffle": [["shuffle", "toggle", "--zone", "Zone One"]],
    "loop": [["loop", "loop_one", "--zone", "Zone One"]],
    "auto-radio": [["auto-radio", "toggle", "--zone", "Zone One"]],
    "volume": [["volume", "--zone", "Zone One", "--set", "40"]],
    "mute": [["mute", "toggle", "--zone", "Zone One"]],
    "standby": [["standby", "--zone", "Zone One", "--control-key", "1"]],
    "toggle-standby": [["toggle-standby", "--zone", "Zone One", "--control-key", "1"]],
    "convenience-switch": [["convenience-switch", "--zone", "Zone One", "--control-key", "1"]],
    "group": [["group", "Zone One", "Office"]],
    "ungroup": [["ungroup", "Zone One", "Office"]],
    "transfer": [["transfer", "--from", "Zone One", "--to", "Office"]],
    "play-from-here": [["play-from-here", "12", "--zone", "Zone One"]],
    "pause": [["pause", "--zone", "Zone One"]],
    "resume": [["resume", "--zone", "Zone One"]],
    "playpause": [["playpause", "--zone", "Zone One"]],
    "stop": [["stop", "--zone", "Zone One"]],
    "next": [["next", "--zone", "Zone One"]],
    "previous": [["previous", "--zone", "Zone One"]],
    "pause-all": [["pause-all"]],
    "art": [["art", "--zone", "Zone One", "--out", "{tmp}/art.jpg"]],
    "image": [["image", "--key", "img-kob", "--out", "{tmp}/image.jpg"]],
    "watch": [["watch", "--duration", "0.2", "--heartbeat", "0.1"]],
    "config show": [["config", "show"]],
    "config path": [["config", "path"]],
    "config init": [["--dry-run", "config", "init"]],
    "config core list": [["config", "core", "list"]],
    "config core add": [["--dry-run", "config", "core", "add", "extra", "--host", "10.0.0.9"]],
    "config core remove": [
        ["config", "core", "add", "extra", "--host", "10.0.0.9"],
        ["--dry-run", "config", "core", "remove", "extra"],
    ],
    "config core use": [["--dry-run", "config", "core", "use", "test"]],
    "config profile list": [["config", "profile", "list"]],
    "config profile add": [["--dry-run", "config", "profile", "add", "evening", "--zone", "Zone One"]],
    "config profile remove": [
        ["config", "profile", "add", "evening", "--zone", "Zone One"],
        ["--dry-run", "config", "profile", "remove", "evening"],
    ],
    "config profile use": [
        ["config", "profile", "add", "evening", "--zone", "Zone One"],
        ["--dry-run", "config", "profile", "use", "evening"],
    ],
    "commands": [["commands"]],
    "schema": [["schema", "zone_list"]],
    "skill show": [["skill", "show"]],
    "skill path": [["skill", "path"]],
    "skill targets": [["skill", "targets"]],
    "skill install": [["--dry-run", "skill", "install", "--target", "hermes"]],
}

# These commands read the library, so their cases run against the synthetic demo library
# (and, for radio-now, a zone playing a track from it) instead of the minimal default one.
LIBRARY_CASES = {"stats", "radio-now"}


@contextmanager
def case_world(command: str, core: FakeRoonCore) -> Iterator[None]:
    """Give a library-reading case its demo library, then put the shared fake Core back."""
    if command not in LIBRARY_CASES:
        yield
        return
    zone = core.zone("zone-living")
    saved = (core.library, copy.deepcopy(zone["now_playing"]))
    core.library = DEMO_LIBRARY
    zone["now_playing"]["three_line"] = {"line1": "Karma Police", "line2": "Radiohead", "line3": "OK Computer"}
    try:
        yield
    finally:
        core.library, zone["now_playing"] = saved


# Click groups print help instead of JSON; their leaf commands are covered above.
GROUPS = {"config", "skill"}

# The golden run needs a deterministic watch: no heartbeat lines race the clock, so
# the stream is exactly one snapshot plus the end event.
GOLDEN_CASES: dict[str, list[list[str]]] = {
    **CASES,
    "watch": [["watch", "--duration", "0.2", "--heartbeat", "0"]],
    "compact": [["zones", "--json", "--compact"]],
    "terse": [["zones", "--json", "--terse", "--compact"]],
}
