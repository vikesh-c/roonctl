"""Read the library through Roon's browse API and find the track a zone is playing.

Roon lists a library track as a title and one subtitle of comma-separated credits,
performers first (``Devlin, Ed Sheeran, Bob Dylan``). There is no artist id and no
play count on the row, so a track is matched by title and by credits. The loaders read
whole levels; the matching is pure.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property

from .browsing import SCAN_MAX_ITEMS, Browser, Level
from .errors import AmbiguousError, NotFoundError
from .models import BrowseItem
from .names import fold_title, plain_title, split_credits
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


def incomplete_warning(level: Level, what: str) -> list[str]:
    """A warning when the scan cap cut a level short, so a count or a miss is not trusted blindly."""
    total = level.listing.get("count")
    if isinstance(total, int) and len(level.items) < total:
        return [f"read only {len(level.items)} of {total} {what}; roonctl scans at most {SCAN_MAX_ITEMS} rows"]
    return []


def is_incomplete(level: Level) -> bool:
    return bool(incomplete_warning(level, ""))


@dataclass(frozen=True)
class LibraryTrack:
    """One library track row; its plain title and credits are prepared on first use.

    Only the rows that share the playing title are ever compared, so folding the other
    rows' credits would be wasted work (about 0.5 s at 50,000 rows).
    """

    row: BrowseItem

    @cached_property
    def title(self) -> str:
        return plain_title(self.row.get("title", ""))

    @cached_property
    def credits(self) -> tuple[str, ...]:
        return split_credits(self.row.get("subtitle"))


class TrackIndex:
    """Library track rows, searchable by song title."""

    def __init__(self, rows: Iterable[BrowseItem]) -> None:
        self._by_title: dict[str, list[LibraryTrack]] = defaultdict(list)
        for row in rows:
            self._by_title[fold_title(row.get("title", ""))].append(LibraryTrack(row))

    def titled(self, title: str) -> list[LibraryTrack]:
        """Every track whose folded title equals the folded ``title``."""
        return self._by_title.get(fold_title(title), [])


def _credited(track: LibraryTrack, wanted: Sequence[str]) -> bool:
    """The row leads with the first now-playing artist and credits the rest somewhere.

    Roon lists performers first, then writers and producers, so an artist found only
    further down the credits wrote or produced the song and did not perform it.
    """
    return bool(wanted) and track.credits[:1] == wanted[:1] and set(wanted) <= set(track.credits)


def _not_found(title: str, artist_line: str, *, complete: bool) -> NotFoundError:
    if not artist_line.strip():
        message = f"{title!r} has no artist line, so it cannot be matched to a library track (a radio stream?)"
    elif complete:
        message = f"{title!r} by {artist_line!r} is not a track in the library"
    else:
        message = f"{title!r} by {artist_line!r} is not among the library tracks roonctl read (the library is larger)"
    return NotFoundError(
        "now_not_resolvable",
        message,
        hint='it may be streamed; start radio with `roonctl play-radio --search "TITLE ARTIST"` instead',
        details={"title": title, "artist": artist_line},
    )


def find_playing_track(
    index: TrackIndex, title: str, artist_line: str, *, complete: bool = True
) -> tuple[BrowseItem, int]:
    """The one library row for what a zone is playing, and how many identical copies exist.

    A row matches when its title equals the playing title ignoring case, punctuation and
    remaster-style labels, and it leads with the first artist of the now-playing line and
    credits the others. Rows whose title reads exactly like the playing one win over rows
    that only fold equal. Rows with the same title and credits are copies of one song (the
    same track on two albums); any other rows that still fit are refused, because picking
    one would be a guess.
    """
    wanted = split_credits(artist_line)
    fits = [track for track in index.titled(title) if _credited(track, wanted)]
    if not fits:
        raise _not_found(title, artist_line, complete=complete)
    exact = [track for track in fits if track.title == plain_title(title)]
    matches = exact or fits
    if len({(track.title, track.credits) for track in matches}) > 1:
        raise AmbiguousError(
            "ambiguous_now_playing",
            f"more than one library track matches {title!r} by {artist_line!r}",
            query=title,
            candidates=[{"title": t.row.get("title"), "subtitle": t.row.get("subtitle")} for t in matches],
            hint="start radio from the exact track with `roonctl play-radio` and a browse path",
        )
    return matches[0].row, len(matches)
