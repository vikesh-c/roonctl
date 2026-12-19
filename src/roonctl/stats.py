"""Library statistics, read through Roon's browse hierarchies and nothing else.

Each hierarchy is read once and counted locally: tracks, albums, artists and genres are
loaded in full (their rows carry the credits and the "N Albums" text the tallies need),
composers and playlists only need the list header. Roon's API exposes no play counts,
years or file formats, so the report says so rather than guessing.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .browsing import Level
from .catalog import incomplete_warning, library_browser, load_hierarchy, load_tracks
from .models import BrowseItem
from .names import fold_artist
from .services import BrowseService, list_of

NOT_AVAILABLE = ("plays", "years", "formats")
_GENRE_SUBTITLE = re.compile(r"(\d+)\s+Artists?\D+(\d+)\s+Albums?", re.IGNORECASE)
# A name containing commas is spread over this many neighbouring credits at most.
_MAX_NAME_PARTS = 4


@dataclass(frozen=True)
class Tally:
    name: str
    count: int


@dataclass(frozen=True)
class GenreTally:
    name: str
    artists: int | None
    albums: int | None


@dataclass(frozen=True)
class LibraryStats:
    counts: Mapping[str, int]
    top_by_tracks: list[Tally]
    top_by_albums: list[Tally]
    genres: list[GenreTally]
    warnings: list[str]

    def to_dict(self, top: int) -> dict[str, object]:
        report: dict[str, object] = {
            "counts": dict(self.counts),
            "top_artists_by_tracks": [{"artist": t.name, "tracks": t.count} for t in self.top_by_tracks[:top]],
            "top_artists_by_albums": [{"artist": t.name, "albums": t.count} for t in self.top_by_albums[:top]],
            "genres": [{"name": g.name, "artists": g.artists, "albums": g.albums} for g in self.genres],
            "top": top,
            "unavailable": list(NOT_AVAILABLE),
        }
        if self.warnings:
            report["warnings"] = list(self.warnings)
        return report


def _header_count(service: BrowseService, hierarchy: str) -> int:
    """A list's size from its header, without reading a single row."""
    count = list_of(service.browse(hierarchy=hierarchy, pop_all=True)).get("count")
    return count if isinstance(count, int) else 0


def _count(level: Level) -> int:
    count = level.listing.get("count")
    return count if isinstance(count, int) else len(level.items)


def primary_artist(credits: str | None, owned: Mapping[str, str]) -> str | None:
    """The artist a track counts toward: the longest owned name its first credits spell.

    ``owned`` maps folded library artist names to their spelling. A name with commas in
    it (``Earth, Wind & Fire``) is recognised across neighbouring credits; a track whose
    leading credits name no library artist counts toward its first credit as written.
    """
    parts = [part.strip() for part in (credits or "").split(",") if part.strip()]
    for size in range(min(_MAX_NAME_PARTS, len(parts)), 0, -1):
        spelled = ", ".join(parts[:size])
        owned_name = owned.get(fold_artist(spelled))
        if owned_name is not None:
            return owned_name
    return parts[0] if parts else None


def _top(counter: Counter[str]) -> list[Tally]:
    return [Tally(name, count) for name, count in sorted(counter.items(), key=lambda entry: (-entry[1], entry[0]))]


def _tracks_per_artist(tracks: Iterable[BrowseItem], owned: Mapping[str, str]) -> list[Tally]:
    counter: Counter[str] = Counter()
    for track in tracks:
        artist = primary_artist(track.get("subtitle"), owned)
        if artist is not None:
            counter[artist] += 1
    return _top(counter)


def _albums_per_artist(albums: Iterable[BrowseItem]) -> list[Tally]:
    return _top(Counter(subtitle for album in albums if (subtitle := album.get("subtitle"))))


def _genres(rows: Iterable[BrowseItem]) -> list[GenreTally]:
    found: list[GenreTally] = []
    for row in rows:
        parsed = _GENRE_SUBTITLE.search(row.get("subtitle") or "")
        found.append(
            GenreTally(row.get("title", ""), int(parsed[1]) if parsed else None, int(parsed[2]) if parsed else None)
        )
    return sorted(found, key=lambda genre: (-(genre.albums or 0), genre.name))


def read_library_stats(service: BrowseService) -> LibraryStats:
    """Count the library with one pass over each hierarchy."""
    tracks = load_tracks(library_browser(service, "browse"))
    albums = load_hierarchy(library_browser(service, "albums"))
    artists = load_hierarchy(library_browser(service, "artists"))
    genres = load_hierarchy(library_browser(service, "genres"))
    owned = {fold_artist(row.get("title", "")): row.get("title", "") for row in artists.items}
    counts = {
        "tracks": _count(tracks),
        "albums": _count(albums),
        "artists": _count(artists),
        "composers": _header_count(service, "composers"),
        "genres": _count(genres),
        "playlists": _header_count(service, "playlists"),
    }
    return LibraryStats(
        counts=counts,
        top_by_tracks=_tracks_per_artist(tracks.items, owned),
        top_by_albums=_albums_per_artist(albums.items),
        genres=_genres(genres.items),
        warnings=[
            warning
            for level, what in ((tracks, "tracks"), (albums, "albums"), (artists, "artists"), (genres, "genres"))
            for warning in incomplete_warning(level, what)
        ],
    )
