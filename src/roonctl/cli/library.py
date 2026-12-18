"""``stats`` and ``radio-now``: commands that read the library through the browse API."""

from __future__ import annotations

from collections.abc import Mapping

import click

from ..browsing import play_item
from ..catalog import TrackIndex, find_playing_track, library_browser, load_tracks
from ..errors import NotFoundError
from ..models import as_mapping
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


def _human_stats(payload: Mapping[str, object]) -> str:
    counts = as_mapping(payload.get("counts"), "stats counts")
    lines = ["Library: " + ", ".join(f"{value} {name}" for name, value in counts.items())]
    for title, key, unit in (
        ("Most tracks", "top_artists_by_tracks", "tracks"),
        ("Most albums", "top_artists_by_albums", "albums"),
    ):
        rows = payload.get(key)
        if isinstance(rows, list) and rows:
            lines.append(f"{title}:")
            lines.extend(f"  {row['artist']}: {row[unit]}" for row in rows if isinstance(row, Mapping))
    unavailable = payload.get("unavailable")
    if isinstance(unavailable, list):
        lines.append("Not available from Roon's API: " + ", ".join(str(name) for name in unavailable))
    return "\n".join(lines)


@click.command(name="radio-now")
@click.pass_obj
def radio_now(state: State) -> None:
    """Start Roon Radio from the track the zone is playing now (replaces the queue).

    The playing track is found in the library by exact title and artist; if it cannot
    be found exactly (a streamed track, or two different library tracks match) the
    command refuses instead of guessing. Use --dry-run to see the plan first.
    """
    client = state.client()
    zone = state.zone(client)[0]
    lines = (zone.zone.get("now_playing") or {}).get("three_line") or {}
    title, artist = lines.get("line1"), lines.get("line2")
    if not title:
        raise NotFoundError(
            "nothing_playing",
            f"zone {zone.name!r} is not playing anything",
            hint="start a track first, or use `roonctl play-radio` to start radio from an item",
            details={"zone": zone.to_dict()},
        )
    level = load_tracks(library_browser(client.browse, "browse", zone_id=zone.zone_id))
    row, copies = find_playing_track(TrackIndex(level.items), title, artist or "")
    before = zone_now(client, zone.zone_id)
    outcome = play_item(
        client.browse,
        row.get("item_key", ""),
        zone_or_output_id=zone.zone_id,
        action_name=RADIO_ACTION,
        dry_run=state.dry_run,
        item_hint=row.get("hint"),
    )
    if not state.dry_run:
        verify_action_effect(
            client, zone, action=outcome.action, item_title=outcome.item_title, leaf=outcome.leaf, before=before
        )
    payload: dict[str, object] = {
        "zone": zone.to_dict(),
        "seed": {
            "title": title,
            "artist": artist,
            "library": {"title": row.get("title"), "subtitle": row.get("subtitle")},
        },
        "resolved_by": "library",
        "copies": copies,
        "replaces_queue": True,
        **outcome.to_dict(),
    }
    emit(state, payload, _human_radio)


def _human_radio(payload: Mapping[str, object]) -> str:
    seed = as_mapping(payload.get("seed"), "radio-now seed")
    verb = "Would start" if payload.get("dry_run") else "Started"
    return f"{verb} Roon Radio from {seed.get('title')} by {seed.get('artist')} (the queue is replaced)."


for _command in (stats, radio_now):
    app.add_command(_command)
