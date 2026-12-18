"""Read the library through Roon's browse API and find the track a zone is playing.

Roon lists a library track as a title and one subtitle of comma-separated credits,
performers first (``Devlin, Ed Sheeran, Bob Dylan``). There is no artist id and no
play count on the row, so a track is matched by folded title and by folded credits.
The loaders read whole levels; the matching is pure.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .browsing import SCAN_MAX_ITEMS, Browser, Level
from .errors import AmbiguousError, NotFoundError
from .models import BrowseItem
from .names import credit_position, fold_title, split_credits
from .services import BrowseService

# One request reads a whole level; a Core that serves fewer rows per reply is followed page by page.
LIBRARY_PAGE_SIZE = 5000
TRACKS_PATH = ("Library", "Tracks")


def library_browser(service: BrowseService, hierarchy: str, *, zone_id: str | None = None) -> Browser:
    """A browser that reads whole library levels in as few requests as the Core allows."""
    return Browser(service, hierarchy, zone_or_output_id=zone_id, page_size=LIBRARY_PAGE_SIZE, max_items=SCAN_MAX_ITEMS)


def load_tracks(browser: Browser) -> Level:
    """Every track in the library (Explore > Library > Tracks), read once."""
    return browser.walk(TRACKS_PATH, complete=True)


def load_hierarchy(browser: Browser) -> Level:
    """The whole top level of a hierarchy (``artists``, ``albums``, ``genres``), read once."""
    browser.reset()
    return browser.load_complete()


@dataclass(frozen=True)
class LibraryTrack:
    """One library track row with its title and credits folded for comparison."""

    row: BrowseItem
    title_key: str
    credits: tuple[str, ...]


class TrackIndex:
    """Library track rows, searchable by song title."""

    def __init__(self, rows: Iterable[BrowseItem]) -> None:
        self._by_title: dict[str, list[LibraryTrack]] = defaultdict(list)
        for row in rows:
            track = LibraryTrack(row, fold_title(row.get("title", "")), split_credits(row.get("subtitle")))
            self._by_title[track.title_key].append(track)

    def titled(self, title: str) -> list[LibraryTrack]:
        """Every track whose folded title equals the folded ``title``."""
        return self._by_title.get(fold_title(title), [])


def _credits_cover(track: LibraryTrack, wanted: Sequence[str]) -> bool:
    return all(credit_position(name, track.credits) is not None for name in wanted)


def find_playing_track(index: TrackIndex, title: str, artist_line: str) -> tuple[BrowseItem, int]:
    """The one library row for what a zone is playing, and how many identical copies exist.

    A row matches when its folded title equals the playing title and it credits every
    artist the now-playing line names. Several rows that read identically are copies of
    one song (the same track on two albums); rows that differ are refused, because
    picking one would be a guess.
    """
    wanted = split_credits(artist_line)
    matches = [track for track in index.titled(title) if wanted and _credits_cover(track, wanted)]
    if not matches:
        raise NotFoundError(
            "now_not_resolvable",
            f"{title!r} by {artist_line!r} is not a track in the library",
            hint='it may be streamed; start radio with `roonctl play-radio --search "TITLE ARTIST"` instead',
            details={"title": title, "artist": artist_line},
        )
    distinct = {(track.title_key, track.credits) for track in matches}
    if len(distinct) > 1:
        raise AmbiguousError(
            "ambiguous_now_playing",
            f"more than one library track matches {title!r} by {artist_line!r}",
            query=title,
            candidates=[{"title": t.row.get("title"), "subtitle": t.row.get("subtitle")} for t in matches],
            hint="start radio from the exact track with `roonctl play-radio` and a browse path",
        )
    return matches[0].row, len(matches)
