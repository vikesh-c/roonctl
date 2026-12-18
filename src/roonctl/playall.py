"""Filtered play-all: select any browse level, then play exactly the matches.

Roon's public API has no bulk "queue these items" request and no queue mutation. What
it does have is a per-item action list whose ``Play Now`` and ``Queue`` actions are
exactly what the Roon apps use. play-all therefore:

1. loads the complete source level (every page, not the first window),
2. filters it on every field each item carries,
3. optionally shuffles and limits the matched set,
4. inspects each matched item's action list (read-only),
5. plays the first with ``Play Now`` and queues the rest with ``Queue`` in one
   connection, or appends all of them with ``Queue`` / ``Add Next``.

Shuffle is done locally: the matched set is randomised before queueing, so playback
order does not depend on Roon's own shuffle setting and the queue holds exactly the
matched items. ``Add Next`` is executed in reverse, because each Roon ``Add Next``
inserts immediately after the current track.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .browsing import Browser, Level, find_item_action, is_action_menu, load_search_results
from .errors import AmbiguousError, NotFoundError, UnsupportedError, UsageError
from .filters import ItemFilter, field_names
from .models import BrowseItem
from .resolve import fold_name, match_one
from .services import browse_error

PLAY_NOW = "Play Now"
QUEUE = "Queue"
ADD_NEXT = "Add Next"
# The documented mode names, in the order they are offered on the command line.
MODES = ("play-now-then-queue", "queue", "add-next")
# Every mode accepts the spaced spelling too, because callers written before 1.0.5
# passed "Add Next" (and the older help printed it). Hyphens and spaces are folded.
MODE_ALIASES = {
    "play now then queue": "play-now-then-queue",
    "queue": "queue",
    "add next": "add-next",
}

# Queue adds go out in paced bursts, not as fast as the socket allows: a
# library-sized play-all fired thousands of browse requests back to back, which
# stalled the Core (multi-second GC pauses, dropped Cast endpoints) and left the
# zone stopped. Ten items per burst with a pause between keeps the sustained rate
# near what a small play-all already proved safe on a real Core.
PLAY_ALL_BATCH_SIZE = 10
PLAY_ALL_BATCH_PAUSE = 0.5
# The largest selection one play-all run may act on. Roon's queue holds 8,000
# items; staying well under that keeps the Core's own queue maintenance away from
# the critical path. Above the cap the command refuses before sending anything.
MAX_QUEUE_ITEMS = 5000


def normalize_mode(value: str) -> str | None:
    """The canonical mode name for a documented or legacy spelling, or None."""
    return MODE_ALIASES.get(" ".join(value.replace("-", " ").split()).casefold())


# A browse level opens with an action row for the whole level: "Play Album" at the top
# of an album, "Play Artist" on an artist, "Play Playlist" on a playlist. Those rows
# are shortcuts for the level, not items inside it, and selecting one plays (or
# queues) everything below it, so play-all must never treat one as a matched item.
# They are recognised by the container-play vocabulary `play` already uses plus an
# empty subtitle, which a real track or album row always carries.
LEVEL_ACTION_TITLES = frozenset({"play album", "play artist", "play playlist", "play track"})


@dataclass(frozen=True)
class ItemPlan:
    """What play-all will do with one matched item."""

    position: int
    title: str
    subtitle: str | None
    item_key: str | None
    hint: str | None
    action: str | None = None
    action_key: str | None = None
    reason: str | None = None
    available: tuple[str, ...] = ()
    # True when the item's own level is a pure action menu (a track), so a play of it
    # puts exactly this item on the zone; an album only starts one of its tracks.
    leaf: bool = False

    @property
    def playable(self) -> bool:
        return self.reason is None and self.action_key is not None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "position": self.position,
            "title": self.title,
            "subtitle": self.subtitle,
            "item_key": self.item_key,
            "hint": self.hint,
            "action": self.action,
            "playable": self.playable,
        }
        if self.available:
            payload["available_actions"] = list(self.available)
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload


@dataclass
class PlayAllPlan:
    items: list[ItemPlan] = field(default_factory=list)
    # Rows skipped before planning because they are the level's own play action.
    ignored: list[ItemPlan] = field(default_factory=list)
    matched: int = 0
    mode: str = "play-now-then-queue"
    shuffle: bool = False
    limit: int | None = None
    hierarchy: str = "browse"
    warnings: list[str] = field(default_factory=list)

    @property
    def playable(self) -> list[ItemPlan]:
        return [item for item in self.items if item.playable]

    @property
    def skipped(self) -> list[ItemPlan]:
        return [*self.ignored, *(item for item in self.items if not item.playable)]

    @property
    def complete(self) -> bool:
        return all(item.playable for item in self.items)

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "action": self.mode,
            "shuffle": self.shuffle,
            "limit": self.limit,
            "matched": self.matched,
            "selected": len(self.items),
            "playable": len(self.playable),
            "complete": self.complete,
            "items": [item.to_dict() for item in self.items],
            "skipped": [item.to_dict() for item in self.skipped],
        }
        if self.warnings:
            payload["warnings"] = list(self.warnings)
        return payload


def _mode_for(action: str | None) -> tuple[str, str, str]:
    """Return (mode name, action for the first item, action for the rest)."""
    mode = "play-now-then-queue" if action is None else normalize_mode(action)
    if mode == "play-now-then-queue":
        return mode, PLAY_NOW, QUEUE
    if mode == "queue":
        return mode, QUEUE, QUEUE
    if mode == "add-next":
        return mode, ADD_NEXT, ADD_NEXT
    raise UsageError(
        f"unsupported play-all action {action!r}",
        hint="pass --action play-now-then-queue, --action queue or --action add-next; "
        "omit it to play the first and queue the rest",
    )


def _available_titles(level: Level) -> tuple[str, ...]:
    return tuple(item.get("title", "") for item in level.items if item.get("hint") in {"action", "action_list"})


def is_level_action_row(item: BrowseItem) -> bool:
    """True for the level's own container action row, which is not an item.

    Only a title in the container-play vocabulary with no subtitle qualifies; a real
    track or album row always carries a subtitle, and a track called "Play" is left
    alone because a bare "Play" is not a level action.
    """
    if item.get("subtitle"):
        return False
    return fold_name(str(item.get("title") or "")) in LEVEL_ACTION_TITLES


def _inspect(browser: Browser, item: BrowseItem, wanted: str) -> ItemPlan:
    """Read one item's action list and locate the action play-all needs."""
    title = item.get("title", "")
    subtitle = item.get("subtitle")
    hint = item.get("hint")
    item_key = item.get("item_key")
    base = ItemPlan(
        position=-1,
        title=title,
        subtitle=subtitle,
        item_key=item_key,
        hint=hint,
    )
    if hint == "action":
        return replace(base, reason="item_is_action", available=(title,))
    start = browser.depth
    try:
        try:
            level = browser.enter(item)
        except (NotFoundError, UsageError, AmbiguousError):
            return replace(base, reason="not_selectable")
        available = _available_titles(level)
        if not available:
            # A plain container (e.g. the "Albums" row inside a genre) has no actions of
            # its own; playing one child would silently play the wrong thing.
            return replace(base, reason="container")
        try:
            action_item, _actions_level = find_item_action(
                browser,
                level,
                wanted,
                hint="run `roonctl browse` on the item to see its available actions",
            )
        except (NotFoundError, AmbiguousError):
            return replace(base, reason="action_not_found", available=available)
        if action_item.get("hint") != "action":
            return replace(base, reason="not_an_action", available=available)
        return replace(
            base,
            action=wanted,
            action_key=action_item.get("item_key"),
            available=available,
            leaf=is_action_menu(level.items),
        )
    finally:
        # Inspection must leave the source list current, or the next item's key and
        # every stored action key would belong to a level that is no longer open.
        browser.pop(browser.depth - start)


def plan_play_all(
    browser: Browser,
    level: Level,
    item_filter: ItemFilter,
    *,
    action: str | None = None,
    limit: int | None = None,
    shuffle: bool = False,
    rng: random.Random | None = None,
) -> PlayAllPlan:
    """Filter, order and inspect the matched set without changing any state."""
    matched = item_filter.filter(level.items)
    if not matched:
        raise NotFoundError(
            "no_items_matched",
            "no item in this browse level matches the filters",
            hint="run `roonctl browse` on the same level, or widen the filters",
            details={
                "filters": item_filter.to_dict(),
                "count": len(level.items),
                "available_fields": field_names(level.items),
            },
        )
    mode, first_action, rest_action = _mode_for(action)
    positions = {id(item): index for index, item in enumerate(level.items)}
    level_actions = [item for item in matched if is_level_action_row(item)]
    candidates = [item for item in matched if not is_level_action_row(item)]
    if not candidates:
        raise UnsupportedError(
            "the browse level holds only its own play action",
            code="not_playable",
            hint="name the level that holds the items, not the row that plays the whole level",
            details={"level_actions": [str(item.get("title") or "") for item in level_actions]},
        )
    ordered = list(candidates)
    if shuffle:
        (rng or random.SystemRandom()).shuffle(ordered)
    if limit is not None:
        ordered = ordered[:limit]
    if len(ordered) > MAX_QUEUE_ITEMS:
        raise UsageError(
            f"play-all selected {len(ordered)} items; one run may act on at most {MAX_QUEUE_ITEMS}",
            hint=f"pass --limit {MAX_QUEUE_ITEMS} or fewer, or narrow the filters",
        )
    plans: list[ItemPlan] = []
    for index, item in enumerate(ordered):
        wanted = first_action if (mode == "play-now-then-queue" and index == 0) else rest_action
        plan = _inspect(browser, item, wanted)
        plans.append(
            ItemPlan(
                position=positions.get(id(item), -1),
                title=plan.title,
                subtitle=plan.subtitle,
                item_key=plan.item_key,
                hint=plan.hint,
                action=plan.action,
                action_key=plan.action_key,
                reason=plan.reason,
                available=plan.available,
                leaf=plan.leaf,
            )
        )
    ignored = [
        ItemPlan(
            position=positions.get(id(item), -1),
            title=str(item.get("title") or ""),
            subtitle=item.get("subtitle"),
            item_key=item.get("item_key"),
            hint=item.get("hint"),
            reason="level_action",
        )
        for item in level_actions
    ]
    return PlayAllPlan(
        items=plans,
        ignored=ignored,
        matched=len(matched),
        mode=mode,
        shuffle=shuffle,
        limit=limit,
        hierarchy=browser.hierarchy,
        warnings=item_filter.warnings(level.items),
    )


def refresh_search_plan(
    browser: Browser,
    plan: PlayAllPlan,
    *,
    query: str,
    category: str | None,
) -> PlayAllPlan:
    """Re-load the search list and bind every playable row to a key valid right now.

    ``plan_play_all`` takes seconds on a real list, and Roon's search engine is shared
    by every client, so the list can be replaced between planning and acting. Reloading
    through ``load_search_results`` refuses a foreign list with the same
    ``search_results_unrelated`` error as the initial load; a list that is ours but has
    moved on fails with ``search_results_changed`` instead of selecting a stale key.
    Items are re-found by title and subtitle in order, so duplicate titles keep their
    own rows.
    """
    browser, level = load_search_results(browser.service, query, browser=browser)
    if category is not None:
        level = browser.enter(find_category(level, category), complete=True)
    rows = list(level.items)
    used: set[int] = set()
    items: list[ItemPlan] = []
    for item in plan.items:
        if not item.playable:
            items.append(item)
            continue
        found = None
        for index, row in enumerate(rows):
            if index in used:
                continue
            if fold_name(str(row.get("title") or "")) != fold_name(item.title):
                continue
            if item.subtitle and fold_name(str(row.get("subtitle") or "")) != fold_name(item.subtitle):
                continue
            found = index
            break
        if found is None:
            raise NotFoundError(
                "search_results_changed",
                f"the search results changed before play-all acted: {item.title!r} is gone",
                hint="the Core serves every client's search from one list; re-run the command",
                details={"item": item.title, "returned": [str(row.get("title") or "") for row in rows]},
            )
        used.add(found)
        items.append(replace(item, item_key=rows[found].get("item_key")))
    return replace(plan, items=items)


def execute_play_all(
    browser: Browser,
    plan: PlayAllPlan,
    *,
    zone_or_output_id: str,
    first_landed: Callable[[], None] | None = None,
    batch_size: int | None = None,
    batch_pause: float | None = None,
    sleep: Callable[[float], None] | None = None,
) -> PlayAllPlan:
    """Send the planned actions in order; a Core refusal raises and stops the run.

    Action keys only work while their own menu is open, so each item is entered again
    from the source list immediately before its action is selected. Selecting an action
    puts the Core back on the source list, which keeps the next item key valid.

    Items go out in paced bursts of ``batch_size`` (default ``PLAY_ALL_BATCH_SIZE``)
    with ``batch_pause`` seconds (default ``PLAY_ALL_BATCH_PAUSE``) between bursts:
    a Core taking thousands of action selections as fast as the socket allows stalls
    and can drop endpoints. A run within a single burst is not paused.

    ``first_landed`` runs after the replacing Play Now is accepted and before anything
    is queued. A Core under load can commit Play Now's queue replacement after later
    Queue selections have already been accepted, which wipes them; the caller uses this
    hook to wait until the replacement is visible before appending.
    """
    source_depth = browser.depth
    usable = plan.playable
    if not usable:
        raise UnsupportedError(
            "none of the matched items exposes the needed action",
            code="not_playable",
            hint="widen or change the filters, or use `roonctl browse` to inspect the level",
            details={"items": [item.to_dict() for item in plan.skipped]},
        )
    if plan.mode == "play-now-then-queue" and not plan.items[0].playable:
        raise UnsupportedError(
            f"the first matched item {plan.items[0].title!r} is not playable",
            code="first_item_not_playable",
            hint="exclude it with --exclude, or reorder with a narrower filter",
            details={"item": plan.items[0].to_dict()},
        )
    order = list(reversed(usable)) if plan.mode == "add-next" else usable
    size = PLAY_ALL_BATCH_SIZE if batch_size is None else max(1, batch_size)
    pause = PLAY_ALL_BATCH_PAUSE if batch_pause is None else batch_pause
    nap = time.sleep if sleep is None else sleep
    total = len(order)
    for index, item in enumerate(order):
        if item.action_key is None:
            raise UnsupportedError(
                f"{item.title!r} has no action key",
                code="not_playable",
                details={"item": item.to_dict()},
            )
        if item.item_key is None:
            raise UnsupportedError(
                f"{item.title!r} has no item key",
                code="not_playable",
                details={"item": item.to_dict()},
            )
        menu_item: BrowseItem = {"item_key": item.item_key, "title": item.title}
        if item.hint:
            menu_item["hint"] = item.hint
        menu = browser.enter(menu_item)
        chosen, _actions_level = find_item_action(
            browser,
            menu,
            item.action or "",
            hint="run `roonctl browse` on the item to see its available actions",
        )
        if chosen.get("hint") != "action":
            raise UnsupportedError(
                f"{item.action!r} is not an executable action for {item.title!r}",
                code="not_an_action",
                details={"item": item.to_dict(), "hint": chosen.get("hint")},
            )
        result = browser.service.browse(
            hierarchy=plan.hierarchy,
            item_key=chosen.get("item_key"),
            zone_or_output_id=zone_or_output_id,
        )
        message = browse_error(result)
        if message is not None:
            raise UnsupportedError(
                f"the Core refused {item.action!r} for {item.title!r}: {message}",
                code="action_refused",
                details={"item": item.to_dict(), "response": result.get("action")},
            )
        browser.depth = source_depth
        if index == 0 and plan.mode == "play-now-then-queue" and first_landed is not None:
            first_landed()
        if pause > 0 and index + 1 < total and (index + 1) % size == 0:
            nap(pause)
    return plan


def find_category(level: Level, category: str) -> BrowseItem:
    """The category group inside a search result (Tracks, Albums, ...)."""
    try:
        item, _matched = match_one(
            category,
            level.items,
            key=lambda entry: entry.get("title", ""),
            kind="category",
            describe=lambda entry: {"title": entry.get("title"), "hint": entry.get("hint")},
            hint="run `roonctl search` to see the groups the Core returned",
        )
    except NotFoundError as exc:
        raise NotFoundError(
            "search_category_not_found",
            f"the search results have no {category!r} group",
            hint="run `roonctl search` to see the groups the Core returned",
            details={"category": category},
        ) from exc
    return item
