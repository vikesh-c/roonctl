"""``stats`` and ``radio-now``: commands that read the library through the browse API."""

from __future__ import annotations

from collections.abc import Mapping

import click

from ..browsing import Level, PlayOutcome, play_item
from ..catalog import TrackIndex, find_playing_track, incomplete_warning, is_incomplete, library_browser, load_tracks
from ..client import RoonClient
from ..errors import NotFoundError
from ..models import BrowseItem, as_mapping
from ..resolve import ResolvedZone
from ..stats import read_library_stats
from ..verify import zone_now
from . import State, app, emit
from .control import verify_action_effect

RADIO_ACTION = "Start Radio"


@click.command()
@click.option("--top", type=click.IntRange(1, 100), default=10, show_default=True, help="Rows in each top list.")
@click.pass_obj
def stats(state: State, top: int) -> None:
    """Library counts, top artists and genres, read through Roon's browse API.

    Counts tracks, albums, artists, composers, genres and playlists, ranks the artists
    you own most tracks and albums of, and lists the genre breakdown. Roon's API does
    not expose plays, years or file formats, so those are never reported. Works from
    any machine that can reach the Core.
    """
    client = state.client()
    report = read_library_stats(client.browse).to_dict(top)
    emit(state, report, _human_stats)


def _count_phrase(name: str, value: object) -> str:
    return f"{value} {name[:-1] if value == 1 else name}"


def _human_stats(payload: Mapping[str, object]) -> str:
    counts = as_mapping(payload.get("counts"), "stats counts")
    lines = ["Library: " + ", ".join(_count_phrase(name, value) for name, value in counts.items())]
    for title, key, unit in (
        ("Most tracks", "top_artists_by_tracks", "tracks"),
        ("Most albums", "top_artists_by_albums", "albums"),
    ):
        rows = payload.get(key)
        if isinstance(rows, list) and rows:
            lines.append(f"{title}:")
            lines.extend(f"  {row['artist']}: {row[unit]}" for row in rows if isinstance(row, Mapping))
    genres = payload.get("genres")
    if isinstance(genres, list) and genres:
        lines.append("Genres:")
        lines.extend(f"  {_genre_line(genre)}" for genre in genres if isinstance(genre, Mapping))
    unavailable = payload.get("unavailable")
    if isinstance(unavailable, list):
        lines.append("Not available from Roon's API: " + ", ".join(str(name) for name in unavailable))
    warnings = payload.get("warnings")
    if isinstance(warnings, list):
        lines.extend(f"Warning: {warning}" for warning in warnings)
    return "\n".join(lines)


def _genre_line(genre: Mapping[str, object]) -> str:
    artists, albums = genre.get("artists"), genre.get("albums")
    if artists is None or albums is None:
        return str(genre.get("name"))
    return f"{genre.get('name')}: {_count_phrase('artists', artists)}, {_count_phrase('albums', albums)}"


@click.command(name="radio-now")
@click.pass_obj
def radio_now(state: State) -> None:
    """Start Roon Radio from the track the zone is playing now (replaces the queue).

    The playing track is looked up in the library by title (ignoring case, punctuation
    and remaster labels) and lead artist. If it is not there (a streamed track), or
    two different library tracks fit, the command refuses instead of guessing. Use
    --dry-run to see the plan first.
    """
    client = state.client()
    zone = state.zone(client)[0]
    title, artist = _now_playing_lines(zone)
    level = load_tracks(library_browser(client.browse, "browse", zone_id=zone.zone_id))
    index = TrackIndex(level.items)
    row, copies = find_playing_track(index, title, artist or "", complete=not is_incomplete(level))
    outcome = _start_radio(state, client, zone, row)
    outcome.warnings.extend(_radio_warnings(level, copies))
    emit(state, _radio_payload(zone, (title, artist), row, copies, outcome), _human_radio)


def _start_radio(state: State, client: RoonClient, zone: ResolvedZone, row: BrowseItem) -> PlayOutcome:
    """Run the row's radio action; a real run is verified against the zone read first."""
    before = None if state.dry_run else zone_now(client, zone.zone_id)
    outcome = play_item(
        client.browse,
        row.get("item_key", ""),
        zone_or_output_id=zone.zone_id,
        action_name=RADIO_ACTION,
        dry_run=state.dry_run,
        item_hint=row.get("hint"),
    )
    if before is not None:
        verify_action_effect(
            client, zone, action=outcome.action, item_title=outcome.item_title, leaf=outcome.leaf, before=before
        )
    return outcome


def _now_playing_lines(zone: ResolvedZone) -> tuple[str, str | None]:
    lines = (zone.zone.get("now_playing") or {}).get("three_line") or {}
    title = lines.get("line1")
    if not title:
        raise NotFoundError(
            "nothing_playing",
            f"zone {zone.name!r} is not playing anything",
            hint="start a track first, or use `roonctl play-radio` to start radio from an item",
            details={"zone": zone.to_dict()},
        )
    return title, lines.get("line2")


def _radio_warnings(level: Level, copies: int) -> list[str]:
    warnings = incomplete_warning(level, "tracks")
    if copies > 1:
        warnings.append(f"{copies} identical library rows match this track; the first was used")
    return warnings


def _radio_payload(
    zone: ResolvedZone, seed: tuple[str, str | None], row: BrowseItem, copies: int, outcome: PlayOutcome
) -> dict[str, object]:
    title, artist = seed
    return {
        "zone": zone.to_dict(),
        "seed": {
            "title": title,
            "artist": artist,
            "library": {"title": row.get("title"), "subtitle": row.get("subtitle")},
        },
        "copies": copies,
        "replaces_queue": True,
        **outcome.to_dict(),
    }


def _human_radio(payload: Mapping[str, object]) -> str:
    seed = as_mapping(payload.get("seed"), "radio-now seed")
    verb = "Would start" if payload.get("dry_run") else "Started"
    return f"{verb} Roon Radio from {seed.get('title')} by {seed.get('artist')} (the queue is replaced)."


for _command in (stats, radio_now):
    app.add_command(_command)
