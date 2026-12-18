"""The play-all command: act on every item that matches the filters."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import click

from ..browsing import Browser, Level, load_search_results
from ..client import RoonClient
from ..errors import UsageError
from ..models import Zone, as_mapping
from ..playall import (
    MODES,
    ItemPlan,
    PlayAllPlan,
    execute_play_all,
    find_category,
    normalize_mode,
    plan_play_all,
    refresh_search_plan,
)
from ..resolve import ResolvedZone
from ..verify import (
    fold_track_title,
    play_shows,
    queue_at_least,
    queue_grew,
    queue_holds,
    wait_for_effect,
    zone_now,
)
from . import State, app, emit
from .filteropts import FilterOptions, filter_options

SEARCH_TYPES = click.Choice(["album", "artist", "track", "playlist"], case_sensitive=False)


class PlayAllMode(click.Choice):  # type: ignore[type-arg]  # click 8.1's Choice is not generic
    """The documented play-all modes, with the older spaced spelling as an alias.

    ``add next`` (and the matching spaced forms of the other modes) was the only
    accepted spelling through 1.0.4; it keeps working, but the value handed to the
    command is always the canonical hyphenated name the docs and JSON use.
    """

    def __init__(self) -> None:
        super().__init__(MODES, case_sensitive=False)

    def convert(self, value: object, param: click.Parameter | None, ctx: click.Context | None) -> str:
        canonical = normalize_mode(value) if isinstance(value, str) else None
        return str(super().convert(canonical if canonical is not None else value, param, ctx))


# The Core applies browse selections asynchronously; the verification window only
# bounds how long a wrong result waits before failing.
PLAY_ALL_VERIFY_TIMEOUT: float | None = None
PLAY_ALL_VERIFY_POLL: float | None = None
# A Play Now on a cold speaker can take longer than a queue update to become visible.
PLAY_ALL_PLAY_NOW_TIMEOUT = 10.0


def _wait_for_play_now(client: RoonClient, zone: ResolvedZone, first: ItemPlan) -> None:
    """Wait until the Core has committed the replacing Play Now.

    Roon applies Play Now by replacing the zone's queue. On a busy Core that
    replacement can land after later Queue selections have been accepted, wiping
    them; the queue is the proof that it has landed. A track's Play Now leaves that
    one row, so the rest of the selection is only appended once the queue holds just
    the played item. An album has no such fixed row count, so its queue only has to
    stop changing.
    """
    last_count: int | None = None
    settled = False

    def check(current: Zone, queue: Callable[[], list[str] | None]) -> str | None:
        nonlocal last_count, settled
        missing = play_shows(current, title=first.title, leaf=first.leaf)
        if missing is not None:
            return missing
        rows = queue()
        if rows is None:
            return "the queue could not be read after Play Now"
        if first.leaf:
            if len(rows) != 1 or rows[0] != fold_track_title(first.title):
                return "the queue still shows the items Play Now replaced"
            return None
        if len(rows) == last_count:
            settled = True
        last_count = len(rows)
        return None if settled else "the queue is still changing after Play Now"

    wait_for_effect(
        client,
        zone,
        check,
        action="play-all (play now)",
        planned=[first.title],
        timeout=PLAY_ALL_PLAY_NOW_TIMEOUT,
        poll=PLAY_ALL_VERIFY_POLL,
    )


def _core_trim_allowance(planned: int) -> int:
    """Rows the Core may itself trim from a large queue, or 0 for a small one.

    Roon's Server trims the front of a queue it deems oversized while items are
    added quickly (its log: "queue got oversized. trimming 1 items from start");
    a library-sized run can end a few rows short of the plan through no fault of
    the command. Lists of 100 items or fewer keep the strict 1.0.3 count.
    """
    if planned <= 100:
        return 0
    return min(50, max(2, planned // 100))


def _verify_play_all(client: RoonClient, zone: ResolvedZone, plan: PlayAllPlan, before: Zone) -> Zone:
    """Fail unless the zone shows what play-all planned.

    A shared search list and session-scoped item keys mean the accepted actions are not
    proof on their own: the zone is. A Play Now of a track must name that track (an
    album only has to start), the queue must hold the items that were queued, and when
    the whole queue is readable it must contain them by title.
    """
    playable = plan.playable
    first = playable[0] if plan.mode == "play-now-then-queue" and playable else None
    appended = [item for item in playable if item is not first]
    # Only a leaf puts its own title in the queue; a container (an album) queues its
    # tracks, so the count is the proof there and the titles would never match.
    appended_titles = [item.title for item in appended if item.leaf]
    started_at = int(before.get("queue_items_remaining") or 0)
    allowance = _core_trim_allowance(len(playable))

    def check(current: Zone, queue: Callable[[], list[str] | None]) -> str | None:
        if first is not None:
            missing = play_shows(current, title=first.title, leaf=first.leaf)
            if missing is None and str(current.get("state") or "") != "playing":
                # The command started this playback; a zone that ends stopped or
                # paused is not a success, even when it still names the track.
                missing = f"the zone is {current.get('state') or 'unknown'}, not playing"
            if missing is not None:
                return missing
            # Play Now replaced the queue, so growth against the old one says nothing:
            # the played item plus everything appended after it must be there, less
            # what the Core trimmed itself.
            missing = queue_at_least(current, minimum=len(playable), tolerance=allowance)
        elif appended:
            missing = queue_grew(current, before_remaining=started_at, minimum=len(appended), tolerance=allowance)
        else:
            missing = None
        if missing is not None:
            return missing
        return queue_holds(queue(), appended_titles)

    after = wait_for_effect(
        client,
        zone,
        check,
        action=f"play-all ({plan.mode})",
        planned=[item.title for item in playable],
        timeout=PLAY_ALL_VERIFY_TIMEOUT,
        poll=PLAY_ALL_VERIFY_POLL,
    )
    if first is not None:
        # Report the Core's own trimming instead of hiding it behind a pass.
        remaining = int(after.get("queue_items_remaining") or 0)
        shortfall = len(playable) - remaining
        if shortfall > 0:
            plan.warnings.append(
                f"the Core's queue holds {remaining} of the {len(playable)} planned items;"
                f" it trimmed {shortfall} itself"
            )
    return after


def _load_source(
    client: RoonClient,
    zone: ResolvedZone,
    *,
    path: Sequence[str],
    hierarchy: str,
    search_query: str | None,
    category: str | None,
) -> tuple[Browser, Level, dict[str, object]]:
    if search_query is not None:
        # The same row check every other --search command uses: a foreign list from the
        # Core-wide search engine is retried, then refused, never played.
        browser, level = load_search_results(client.browse, search_query, zone_or_output_id=zone.zone_id)
        if category is not None:
            level = browser.enter(find_category(level, category), complete=True)
        source: dict[str, object] = {"hierarchy": "search", "search": search_query, "type": category}
    else:
        browser = Browser(client.browse, hierarchy, zone_or_output_id=zone.zone_id)
        if path:
            level = browser.walk(path, complete=True)
        else:
            browser.reset()
            level = browser.load_complete()
        source = {"hierarchy": hierarchy, "path": list(path)}
    source.update(
        {
            "title": level.listing.get("title"),
            "count": level.listing.get("count"),
            "loaded": len(level.items),
        }
    )
    return browser, level, source


def _pattern_rows(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


def _human(payload: Mapping[str, object]) -> str:
    zone = as_mapping(payload.get("zone"), "play-all zone")
    source = as_mapping(payload.get("source"), "play-all source")
    filters = as_mapping(payload.get("filters"), "play-all filters")
    lines = [
        f"Zone: {zone.get('display_name')}",
        f"Source: {source.get('title') or source.get('path') or source.get('search') or source.get('hierarchy')}"
        f" ({source.get('loaded')} loaded, {source.get('count')} listed)",
    ]
    matches = _pattern_rows(filters.get("match"))
    excludes = _pattern_rows(filters.get("exclude"))
    if matches or excludes:
        parts = [f"{pattern.get('field') or 'any'} ~ {pattern.get('text')!r}" for pattern in matches]
        parts.extend(f"not {pattern.get('field') or 'any'} ~ {pattern.get('text')!r}" for pattern in excludes)
        lines.append("Filters: " + ", ".join(parts))
    warnings = payload.get("warnings")
    if isinstance(warnings, list):
        lines.extend(f"Warning: {warning}" for warning in warnings)
    ordering = "shuffled" if payload.get("shuffle") else "source order"
    limited = f", limit {payload['limit']}" if payload.get("limit") is not None else ""
    lines.append(
        f"Matched {payload['matched']}; selected {payload['selected']} ({ordering}{limited}); mode {payload['action']}"
    )
    items = payload.get("items")
    rows = [item for item in items if isinstance(item, Mapping)] if isinstance(items, list) else []
    for index, item in enumerate(rows, start=1):
        subtitle = f" — {item['subtitle']}" if item.get("subtitle") else ""
        if item.get("playable"):
            lines.append(f"{index:>3}. {item.get('title')}{subtitle} → {item.get('action')}")
        else:
            lines.append(f"{index:>3}. {item.get('title')}{subtitle} → skipped ({item.get('reason')})")
    if payload.get("shuffle"):
        lines.append("Shuffle is local: the matched items were randomised before queueing.")
    if payload.get("dry_run"):
        lines.append("Dry run: no state-changing request was sent.")
    else:
        lines.append(f"Done. Zone state is {payload.get('state_after') or 'unknown'}.")
    return "\n".join(lines)


@click.command(name="play-all")
@click.argument("path", nargs=-1)
@click.option("--hierarchy", default="browse", help="Browse hierarchy to read when no path is given (default: browse).")
@click.option("--search", "search_query", default=None, help="Use these search results as the source list.")
@click.option("--type", "category", type=SEARCH_TYPES, default=None, help="Drill into this search-result group.")
@click.option("--limit", type=click.IntRange(min=1), default=None, help="Play at most N matches (after shuffling).")
@click.option("--shuffle", is_flag=True, help="Randomise the matched items before queueing (local order).")
@click.option(
    "--action",
    "add_action",
    type=PlayAllMode(),
    default=None,
    help="Mode: play-now-then-queue (default) plays the first match and queues the rest; "
    "queue appends every match; add-next inserts every match after the current track.",
)
@filter_options
@click.pass_obj
def play_all(
    state: State,
    /,
    path: Sequence[str],
    hierarchy: str,
    search_query: str | None,
    category: str | None,
    limit: int | None,
    shuffle: bool,
    add_action: str | None,
    **filter_values: Any,
) -> None:
    """Play every item in a browse list that matches the filters.

    The path names the list itself, so `play-all TIDAL "Your Favorites" Tracks`
    filters the tracks level. Without a path, --hierarchy names the list
    (`play-all --hierarchy albums`). `--search TEXT --type track` uses search
    results. Paging reads the whole level, never just the first page.
    """
    if search_query is not None and path:
        raise UsageError(
            "pass either --search or a browse path, not both",
            hint='roonctl play-all --zone "Studio" --search "test band" --type track',
        )
    if category is not None and search_query is None:
        raise UsageError("--type requires --search", hint="add --search TEXT or drop --type")
    if search_query is not None and hierarchy != "browse":
        raise UsageError("--hierarchy does not apply to --search", hint="drop --hierarchy")
    item_filter = FilterOptions(**filter_values).build()
    client = state.client()
    zone, _outputs = state.zone(client)
    browser, level, source = _load_source(
        client,
        zone,
        path=path,
        hierarchy=hierarchy,
        search_query=search_query,
        category=category,
    )
    plan: PlayAllPlan = plan_play_all(
        browser,
        level,
        item_filter,
        action=add_action,
        limit=limit,
        shuffle=shuffle,
    )
    state_after = None
    if not state.dry_run:
        if search_query is not None:
            # Planning takes seconds and the Core's search list is shared, so the rows
            # are re-read through the same guard before anything is selected.
            plan = refresh_search_plan(browser, plan, query=search_query, category=category)
        before = zone_now(client, zone.zone_id)
        playable = plan.playable
        first = playable[0] if plan.mode == "play-now-then-queue" and playable else None
        execute_play_all(
            browser,
            plan,
            zone_or_output_id=zone.zone_id,
            first_landed=(lambda: _wait_for_play_now(client, zone, first)) if first is not None else None,
        )
        state_after = _verify_play_all(client, zone, plan, before).get("state")
    payload = {
        "command": "play-all",
        "dry_run": state.dry_run,
        "zone": zone.to_dict(),
        "source": source,
        "filters": item_filter.to_dict(),
        **plan.to_dict(),
        "executed": not state.dry_run,
    }
    if state_after is not None:
        payload["state_after"] = state_after
    emit(state, payload, _human)


app.add_command(play_all)
