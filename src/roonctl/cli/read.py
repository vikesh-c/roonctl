"""Read-only commands: zones, outputs, now playing, queue, browse and search."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import click

from ..browsing import Browser, Level, raise_for_browse_error
from ..browsing import library as browse_library
from ..browsing import search as search_items
from ..client import RoonClient
from ..errors import NotFoundError, UsageError
from ..filters import ItemFilter, field_names
from ..models import BrowseItem, Output
from ..render import human_browse, human_now, human_outputs, human_queue, human_zones
from ..resolve import outputs_for_zone, resolve_zone
from ..verify import queue_snapshot
from ..volume import volume_percent
from . import State, app, emit, zones_view
from .filteropts import FilterOptions, filter_options


def _outputs_view(outputs: Sequence[Output]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for output in outputs:
        item = dict(output)
        percent = volume_percent(output)
        if percent is not None:
            item["volume_percent"] = percent
        result.append(item)
    return result


@click.command()
@click.pass_obj
def zones(state: State) -> None:
    """List zones, their state, volume and now-playing line."""
    client = state.client()
    all_zones = client.zones()
    outputs = client.outputs()
    if state.zone_query:
        all_zones = [resolve_zone(all_zones, state.zone_query).zone]
    payload = zones_view(all_zones, outputs)
    emit(state, payload, lambda _data: human_zones(all_zones))


@click.command()
@click.pass_obj
def outputs(state: State) -> None:
    """List outputs (the endpoints inside zones) with volume."""
    client = state.client()
    all_outputs = client.outputs()
    if state.zone_query:
        selected = resolve_zone(client.zones(), state.zone_query)
        all_outputs = outputs_for_zone(selected.zone, all_outputs)
    payload = _outputs_view(all_outputs)
    emit(state, payload, lambda _data: human_outputs(all_outputs))


@click.command()
@click.pass_obj
def now(state: State) -> None:
    """Show what a zone is playing, with seek position and settings."""
    client = state.client()
    selected, outputs = state.zone(client)
    zone = selected.zone
    payload = {
        "zone_id": zone.get("zone_id"),
        "display_name": zone.get("display_name"),
        "state": zone.get("state"),
        "now_playing": zone.get("now_playing") or {},
        "settings": zone.get("settings") or {},
        "outputs": _outputs_view(outputs_for_zone(zone, outputs)),
    }
    emit(state, payload, lambda _data: human_now(zone))


@click.command()
@click.option(
    "--limit", type=click.IntRange(1, 500), default=50, show_default=True, help="Maximum queue items to read."
)
@click.pass_obj
def queue(state: State, limit: int) -> None:
    """Read a zone's play queue (Roon's queue is read-only by API design)."""
    client = state.client()
    selected, _outputs = state.zone(client)
    items = queue_snapshot(client, selected.zone_id, limit)
    payload = {"zone": selected.to_dict(), "items": items}
    emit(state, payload, lambda _data: human_queue(items, selected.name))


def _load_level(browser: Browser, *, scan: bool, load_offset: int, load_limit: int | None, wanted: int | None) -> Level:
    return (
        browser.load_complete(offset=load_offset, limit=load_limit)
        if scan
        else browser.load_all(offset=load_offset, limit=wanted)
    )


def _browse_message(
    state: State,
    hierarchy: str,
    path: Sequence[str],
    input_text: str | None,
    result: Mapping[str, object],
) -> None:
    message = str(result.get("message") or "")
    payload: dict[str, object] = {
        "hierarchy": hierarchy,
        "path": list(path),
        "title": message,
        "count": None,
        "level": None,
        "offset": 0,
        "input": input_text,
        "match": None,
        "query": None,
        "action": "message",
        "message": message,
        "is_error": bool(result.get("is_error")),
        "items": [],
    }
    emit(state, payload, lambda data: f"{data['message']}")


def _browse_payload(
    hierarchy: str,
    path: Sequence[str],
    offset: int,
    input_text: str | None,
    item_filter: ItemFilter,
    level: Level,
    items: Sequence[BrowseItem],
) -> dict[str, object]:
    payload: dict[str, object] = {
        "hierarchy": hierarchy,
        "path": list(path),
        "title": level.listing.get("title"),
        "count": level.listing.get("count"),
        "level": level.listing.get("level"),
        "offset": offset,
        "input": input_text,
        "filters": item_filter.to_dict(),
        "match": None,
        "query": None,
        "list": level.listing,
        "items": items,
    }
    warnings = item_filter.warnings(level.items) if item_filter.active else []
    if warnings:
        payload["warnings"] = warnings
    return payload


@click.command()
@click.argument("path", nargs=-1)
@click.option("--hierarchy", default="browse", show_default=True, help="Browse hierarchy name.")
@click.option("--limit", type=click.IntRange(1, 2000), default=50, show_default=True, help="Items to show.")
@click.option("--all", "show_all", is_flag=True, help="Show up to --max-items.")
@click.option("--offset", type=click.IntRange(min=0), default=0, show_default=True)
@click.option(
    "--item-key",
    default=None,
    help="Browse this item_key directly; needs --item-hint and refuses actions.",
)
@click.option(
    "--item-hint",
    type=click.Choice(["list", "action_list", "action"]),
    default=None,
    help="Hint for --item-key, from the item's browse output. 'action' is refused.",
)
@click.option("--input", "input_text", default=None, help="Send input to an input_prompt item (e.g. a search box).")
@filter_options
@click.option("--max-items", type=click.IntRange(1, 5000), default=2000, show_default=True)
@click.pass_obj
def browse(
    state: State,
    /,
    path: Sequence[str],
    hierarchy: str,
    limit: int,
    show_all: bool,
    offset: int,
    item_key: str | None,
    item_hint: str | None,
    input_text: str | None,
    max_items: int,
    **filter_values: Any,
) -> None:
    """Read any browse hierarchy, optionally descending a path of item titles."""
    if item_key and path:
        raise UsageError(
            "pass a browse path or --item-key, not both",
            hint="an item_key already names the item",
            code="ambiguous_target",
        )
    if item_key is not None:
        if item_hint is None:
            raise UsageError(
                "--item-key needs --item-hint",
                hint="pass the hint browse showed for the item: list or action_list",
                code="item_hint_required",
            )
        if item_hint == "action":
            raise UsageError(
                "this item is an action; selecting it would execute it",
                hint="use `roonctl play` or `roonctl action` to run an action",
                code="action_item",
            )
    elif item_hint is not None:
        raise UsageError(
            "--item-hint only applies with --item-key",
            hint="pass the item's key too, or drop --item-hint",
            code="item_hint_without_key",
        )
    item_filter = FilterOptions(**filter_values).build()
    wanted = None if show_all else limit
    # A local filter must scan the whole level, or it silently misses any item past
    # the first page. The offset then applies to the matches.
    scan = item_filter.active
    load_offset = 0 if scan else offset
    load_limit = None if scan else wanted
    if item_key is not None and state.dry_run:
        # Selecting an item is never replayed under --dry-run, even when the caller
        # declared a hint that should only navigate.
        payload: dict[str, object] = {
            "hierarchy": hierarchy,
            "path": list(path),
            "title": None,
            "count": None,
            "level": None,
            "offset": offset,
            "input": input_text,
            "filters": item_filter.to_dict(),
            "match": None,
            "query": None,
            "action": "select",
            "item_key": item_key,
            "item_hint": item_hint,
            "executed": False,
            "dry_run": True,
            "items": [],
        }
        emit(state, payload, lambda _data: f"would select {item_key} ({item_hint}); nothing was sent")
        return
    client = state.client()
    selected = state.optional_zone(client)
    zone_id = selected.zone_id if selected else None
    browser = Browser(client.browse, hierarchy, zone_or_output_id=zone_id, max_items=max_items)
    if item_key:
        result = client.browse.browse(
            hierarchy=hierarchy, item_key=item_key, input_text=input_text, zone_or_output_id=zone_id
        )
        raise_for_browse_error(result)
        if result.get("action") == "message":
            _browse_message(state, hierarchy, path, input_text, result)
            return
        level = _load_level(browser, scan=scan, load_offset=load_offset, load_limit=load_limit, wanted=wanted)
    elif path:
        level = browser.walk(path, limit=load_limit, offset=load_offset, complete=scan, input_text=input_text)
    else:
        browser.reset(input_text=input_text)
        level = _load_level(browser, scan=scan, load_offset=load_offset, load_limit=load_limit, wanted=wanted)

    items = level.items
    if item_filter.active:
        items = item_filter.filter(items)
        if not items:
            raise NotFoundError(
                "no_items_matched",
                "no item at this level matches the filters",
                hint="run the same command without the filters, or check `--match-field` names",
                details={
                    "filters": item_filter.to_dict(),
                    "level": level.listing.get("title"),
                    "available_fields": field_names(level.items),
                },
            )
        items = items[offset:] if show_all else items[offset : offset + limit]
    payload = _browse_payload(hierarchy, path, offset, input_text, item_filter, level, items)
    emit(state, payload, lambda _data: human_browse(items, level.listing.get("title"), offset))


@click.command()
@click.argument("query")
@click.option("--limit", type=click.IntRange(1, 500), default=50, show_default=True)
@click.pass_obj
def search(state: State, query: str, limit: int) -> None:
    """Search the library and streaming services as the Core exposes them."""
    client = state.client()
    selected = state.optional_zone(client)
    level = search_items(client.browse, query, zone_or_output_id=selected.zone_id if selected else None, limit=limit)
    title = level.listing.get("title") or f"search: {query}"
    payload: dict[str, object] = {
        "hierarchy": "search",
        "path": [],
        "title": title,
        "count": level.listing.get("count"),
        "level": level.listing.get("level"),
        "offset": 0,
        "match": None,
        "query": query,
        "items": level.items,
    }
    emit(state, payload, lambda _data: human_browse(level.items, title, 0))


def _library_command(name: str, hierarchy: str, help_text: str, *, path: Sequence[str] = ()) -> None:
    @click.command(name=name, help=help_text)
    @click.option("--limit", type=click.IntRange(1, 2000), default=50, show_default=True)
    @click.option("--all", "show_all", is_flag=True, help="Show up to 2000 items.")
    @click.option("--offset", type=click.IntRange(min=0), default=0, show_default=True)
    @filter_options
    @click.pass_obj
    def command(
        state: State,
        /,
        limit: int,
        show_all: bool,
        offset: int,
        **filter_values: Any,
    ) -> None:
        client: RoonClient = state.client()
        selected = state.optional_zone(client)
        item_filter = FilterOptions(**filter_values).build()
        level: Level = browse_library(
            client.browse,
            hierarchy,
            path=path,
            zone_or_output_id=selected.zone_id if selected else None,
            limit=None if show_all else limit,
            offset=offset,
            item_filter=item_filter if item_filter.active else None,
        )
        items = level.items
        filters = item_filter.to_dict()
        payload = {
            "hierarchy": hierarchy,
            "path": list(path),
            "title": level.listing.get("title"),
            "count": level.listing.get("count"),
            "level": level.listing.get("level"),
            "offset": offset,
            "filters": filters,
            "match": None,
            "query": None,
            "items": items,
        }
        if level.warnings:
            payload["warnings"] = level.warnings
        emit(state, payload, lambda _data: human_browse(items, level.listing.get("title"), offset))

    command.__doc__ = help_text
    app.add_command(command)


_library_command("albums", "albums", "List albums.")
_library_command("artists", "artists", "List artists.")
# Roon has no "tracks" hierarchy: tracks are only reachable through Explore > Library > Tracks.
_library_command("tracks", "browse", "List tracks (Explore > Library > Tracks).", path=("Library", "Tracks"))
_library_command("genres", "genres", "List genres.")
_library_command("composers", "composers", "List composers.")
_library_command("playlists", "playlists", "List playlists.")
_library_command("internet-radio", "internet_radio", "List internet radio stations.")

for _command in (zones, outputs, now, queue, browse, search):
    app.add_command(_command)
