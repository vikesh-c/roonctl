"""Browse navigation and playback actions.

Roon's browse stack lives on the Core and is per connection. Every command here
starts from the top of a hierarchy, so a one-shot CLI process behaves the same as an
interactive session. ``browse`` is deliberately read-only: it refuses to select an
item whose hint is ``action``, because selecting one can start playback.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from .errors import NotFoundError, RefusedError, UnsupportedError, UsageError
from .filters import ItemFilter, ItemSelector, field_names
from .models import BrowseItem, BrowseList
from .resolve import fold_name, match_one
from .services import BrowseService, browse_error, list_of

DEFAULT_PAGE_SIZE = 500
DEFAULT_MAX_ITEMS = 2000

# Resolution (finding a title a user named) must scan the whole list before it can
# say "not found". This cap only protects against a runaway Core; the largest real
# lists seen are a few thousand items.
SCAN_MAX_ITEMS = 50000

# A search hit is a list: the album, artist, track or playlist itself has to be
# entered before the Core exposes its action list. Drill at most this deep, visit at
# most this many nodes (each one is a browse request) and expand at most this many
# action lists, so a bad query fails in bounded time instead of walking the library.
SEARCH_CATEGORIES = {"album": "Albums", "artist": "Artists", "track": "Tracks", "playlist": "Playlists"}
SEARCH_MAX_DEPTH = 6
SEARCH_MAX_NODES = 12
SEARCH_MAX_ACTION_HOPS = 4

# Roon serves every client's search from one Core-wide engine. A search issued while
# another client's query is still the engine's current result comes back as that
# other query's list, with our query echoed in ``list.subtitle``; the Core will not
# repair it, and ``refresh_list`` returns the same foreign rows. The rows themselves
# are the only signal, so every distinctive word of the query must appear in one hit.
# Retry a few times to let our own query win the race, then refuse to act.
SEARCH_SETTLE_ATTEMPTS = 4
SEARCH_SETTLE_DELAY = 0.3
SEARCH_WORD_MIN_LENGTH = 4


def _title(item: BrowseItem) -> str:
    return item.get("title", "")


def describe_item(item: BrowseItem) -> dict[str, object]:
    return {
        "title": _title(item),
        "item_key": item.get("item_key"),
        "hint": item.get("hint"),
        "subtitle": item.get("subtitle"),
    }


def raise_for_browse_error(result: Mapping[str, object]) -> None:
    """Turn a browse reply that carries an error message into a ``RefusedError``.

    ``InvalidItemKey`` is the Core saying the key no longer names a row in the live
    browse session (they are per-session and expire), so the error points the caller
    at a route that resolves the item again instead of at the Core's health.
    """
    message = browse_error(result)
    if message is None:
        return
    hint = None
    if "invaliditemkey" in message.casefold() or "invalid item key" in message.casefold():
        hint = (
            "item keys belong to the browse session that produced them and expire with it; "
            "re-run the browse path, use --search, or pass a path instead of a stored key"
        )
    raise RefusedError(message, code="browse_refused", hint=hint, details={"action": result.get("action")})


@dataclass
class Level:
    items: list[BrowseItem] = field(default_factory=list)
    listing: BrowseList = field(default_factory=BrowseList)
    offset: int = 0
    warnings: list[str] = field(default_factory=list)


class Browser:
    """One browse hierarchy for one connection."""

    def __init__(
        self,
        service: BrowseService,
        hierarchy: str,
        *,
        zone_or_output_id: str | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_items: int = DEFAULT_MAX_ITEMS,
    ) -> None:
        self.service = service
        self.hierarchy = hierarchy
        self.zone_or_output_id = zone_or_output_id
        self.page_size = max(1, page_size)
        self.max_items = max(1, max_items)
        # How many levels below the last reset the Core's browse stack sits. Selecting
        # an item pushes one; an action menu may push more.
        self.depth = 0

    def reset(self, *, input_text: str | None = None) -> None:
        result = self.service.browse(
            hierarchy=self.hierarchy,
            input_text=input_text,
            zone_or_output_id=self.zone_or_output_id,
            pop_all=True,
        )
        raise_for_browse_error(result)
        self.depth = 0

    def _load_pages(self, offset: int, target: int) -> Level:
        items: list[BrowseItem] = []
        listing: BrowseList = BrowseList()
        position = max(0, offset)
        first = True
        while len(items) < target:
            wanted = min(self.page_size, target - len(items))
            page, listing, returned_offset = self.service.load(
                hierarchy=self.hierarchy,
                offset=position,
                count=wanted,
            )
            if first:
                position = returned_offset
                first = False
            if not page:
                break
            items.extend(page)
            position += len(page)
            count = listing.get("count")
            if isinstance(count, int) and position >= count:
                break
        return Level(items=items, listing=listing, offset=offset)

    def load(self, *, offset: int = 0, limit: int | None = None) -> Level:
        target = min(limit if limit is not None else self.page_size, self.max_items)
        return self._load_pages(offset, target)

    def load_all(self, *, offset: int = 0, limit: int | None = None) -> Level:
        """Load the rest of a level, up to ``max_items``."""
        target = min(limit if limit is not None else self.max_items, self.max_items)
        return self._load_pages(offset, target)

    def load_complete(self, *, offset: int = 0, limit: int | None = None) -> Level:
        """Load the whole level so a title can be resolved before declaring it absent."""
        target = SCAN_MAX_ITEMS if limit is None else min(limit, SCAN_MAX_ITEMS)
        return self._load_pages(offset, target)

    def enter(
        self,
        item: BrowseItem,
        *,
        limit: int | None = None,
        offset: int = 0,
        complete: bool = False,
        input_text: str | None = None,
    ) -> Level:
        hint = item.get("hint")
        if hint == "action":
            raise UsageError(
                f"{_title(item)!r} is an action; selecting it would execute it",
                hint="use `roonctl play` or `roonctl action` to run an action",
                code="action_item",
            )
        item_key = item.get("item_key")
        if not item_key:
            raise NotFoundError("item_not_selectable", f"{_title(item)!r} has no item_key")
        result = self.service.browse(
            hierarchy=self.hierarchy,
            item_key=item_key,
            input_text=input_text,
            zone_or_output_id=self.zone_or_output_id,
        )
        raise_for_browse_error(result)
        action = result.get("action")
        if action in {"message", "none"}:
            return Level(items=[], listing=list_of(result), offset=0)
        self.depth += 1
        if complete:
            return self.load_complete(offset=offset, limit=limit)
        return self.load_all(offset=offset, limit=limit)

    def pop(self, levels: int = 1) -> None:
        """Pop levels off the Core's browse stack, then reload the exposed level."""
        if levels < 1:
            return
        result = self.service.browse(
            hierarchy=self.hierarchy,
            zone_or_output_id=self.zone_or_output_id,
            pop_levels=levels,
        )
        raise_for_browse_error(result)
        self.depth = max(0, self.depth - levels)

    def walk(
        self,
        path: Sequence[str],
        *,
        limit: int | None = None,
        offset: int = 0,
        complete: bool = False,
        input_text: str | None = None,
    ) -> Level:
        """Descend through item titles, returning the final level.

        Intermediate levels are searched in full so a target that sits past the
        display limit is still found. ``complete`` makes the final level complete
        too, for a title match that must scan everything.
        """
        self.reset()
        level = self.load_complete()
        for index, element in enumerate(path):
            item, _matched = match_one(
                element,
                level.items,
                key=_title,
                kind="item",
                describe=describe_item,
                hint="run `roonctl browse` to see the current level",
            )
            final = index == len(path) - 1
            level = self.enter(
                item,
                limit=limit if final else None,
                offset=offset if final else 0,
                complete=complete if final else True,
                input_text=input_text if final else None,
            )
        return level


def library(
    service: BrowseService,
    hierarchy: str,
    *,
    path: Sequence[str] = (),
    zone_or_output_id: str | None = None,
    limit: int | None = 50,
    offset: int = 0,
    match: str | None = None,
    item_filter: ItemFilter | None = None,
) -> Level:
    browser = Browser(service, hierarchy, zone_or_output_id=zone_or_output_id)
    if match is None and item_filter is None:
        if path:
            # Some lists (tracks) have no hierarchy of their own; Roon exposes them
            # only by descending the general browse tree (Explore > Library > Tracks).
            return browser.walk(path, limit=limit, offset=offset)
        browser.reset()
        return browser.load_all(offset=offset, limit=limit)
    if path:
        level = browser.walk(path, complete=True)
    else:
        browser.reset()
        level = browser.load_complete()
    warning_list: list[str] = []
    if item_filter is not None:
        warning_list = item_filter.warnings(level.items)
        filtered = item_filter.filter(level.items)
        if not filtered:
            raise NotFoundError(
                "no_items_matched",
                f"no item in {hierarchy} matches the filters",
                hint=f"roonctl browse {hierarchy} --all",
                details={
                    "hierarchy": hierarchy,
                    "filters": item_filter.to_dict(),
                    "count": len(level.items),
                    "available_fields": field_names(level.items),
                },
            )
    else:
        folded = fold_name(match or "")
        filtered = [item for item in level.items if folded in fold_name(_title(item))]
        if not filtered:
            raise NotFoundError(
                "item_not_found",
                f"no item in {hierarchy} contains {match!r}",
                hint=f"roonctl browse {hierarchy} --all",
                details={"hierarchy": hierarchy, "match": match, "count": len(level.items)},
            )
    window = filtered[offset:] if limit is None else filtered[offset : offset + limit]
    return Level(items=window, listing=level.listing, offset=offset, warnings=warning_list)


def search(
    service: BrowseService,
    query: str,
    *,
    zone_or_output_id: str | None = None,
    limit: int | None = 50,
) -> Level:
    browser = Browser(service, "search", zone_or_output_id=zone_or_output_id)
    browser.reset(input_text=query)
    return browser.load_all(limit=limit)


@dataclass
class PlayOutcome:
    item_title: str
    item_key: str | None
    action: str
    executed: bool
    dry_run: bool
    actions: list[str] = field(default_factory=list)
    search_path: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # True when the item is a leaf (a track): the zone must name it. False when it is a
    # container (an album, artist, playlist): playback starting is all that is asserted.
    leaf: bool = False

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "item": self.item_title,
            "item_key": self.item_key,
            "action": self.action,
            "executed": self.executed,
            "dry_run": self.dry_run,
            "available_actions": self.actions,
        }
        if self.search_path:
            data["search_path"] = self.search_path
        if self.warnings:
            data["warnings"] = list(self.warnings)
        return data


def _action_candidates(items: Sequence[BrowseItem]) -> list[BrowseItem]:
    return [item for item in items if item.get("hint") in {"action", "action_list"}]


# Ordered: the first title present at a level is the one ``play`` chooses.
PLAY_ACTION_PRIORITY = ("Play Now", "Play Album", "Play Artist", "Play Track", "Play Playlist")
# Folded titles that start content. ``play`` alone appears on some playlist rows;
# radio is deliberately absent because ``play-radio`` asks for it by name.
PLAY_ACTION_TITLES = {title.casefold() for title in PLAY_ACTION_PRIORITY} | {"play"}


def choose_action(items: Sequence[BrowseItem], requested: str | None) -> BrowseItem:
    candidates = _action_candidates(items)
    if requested:
        chosen, _ = match_one(
            requested,
            candidates,
            key=_title,
            kind="action",
            describe=describe_item,
            hint="pass the exact action title shown by `roonctl browse`",
        )
        return chosen
    for wanted in PLAY_ACTION_PRIORITY:
        for item in candidates:
            if _title(item).casefold() == wanted.casefold():
                return item
    available = [_title(item) for item in candidates]
    raise UnsupportedError(
        "this item offers no play action",
        code="not_playable",
        hint="browse into the item to see what actions it offers, or use `roonctl action` with the exact title",
        details={"available_actions": available},
    )


def play_item(
    service: BrowseService,
    item_key: str,
    *,
    zone_or_output_id: str,
    action_name: str | None = None,
    dry_run: bool = False,
    item_hint: str | None = None,
    limit: int | None = None,
    hierarchy: str = "browse",
) -> PlayOutcome:
    """Select an item, then its play action. Read-only when ``dry_run`` is set.

    An item whose hint is ``action`` is itself the action (an internet radio
    station, for example): selecting it starts playback, so ``--dry-run`` plans
    without sending it. Search results live in the ``search`` hierarchy; keys are
    only valid there, so the caller passes the hierarchy the key came from.
    """
    if item_hint == "action":
        title = item_key
        if not dry_run:
            result = service.browse(
                hierarchy=hierarchy,
                item_key=item_key,
                zone_or_output_id=zone_or_output_id,
            )
            raise_for_browse_error(result)
            title = str(result.get("message") or item_key)
        return PlayOutcome(
            item_title=title,
            item_key=item_key,
            action="(select item)",
            executed=not dry_run,
            dry_run=dry_run,
            actions=["(select item)"],
            leaf=True,
            warnings=(
                ["a dry run cannot check an action item_key; the Core validates it only when the item is selected"]
                if dry_run
                else []
            ),
        )
    if dry_run and item_hint is None:
        raise UsageError(
            "--dry-run with --item-key needs --item-hint",
            hint="pass --item-hint action for a playable leaf, or use a browse path",
            code="item_hint_required",
        )
    browser = Browser(service, hierarchy, zone_or_output_id=zone_or_output_id)
    result = service.browse(
        hierarchy=hierarchy,
        item_key=item_key,
        zone_or_output_id=zone_or_output_id,
    )
    raise_for_browse_error(result)
    level = browser.load_all(limit=limit or DEFAULT_PAGE_SIZE)
    title = level.listing.get("title") or ""
    # A track's own level holds nothing but its actions; an album's still lists the
    # album's tracks. That is the difference between "the zone must name this item"
    # and "the zone only has to start playing something from it".
    leaf = is_action_menu(level.items)

    if action_name is not None:
        chosen, actions_level = find_item_action(
            browser,
            level,
            action_name,
            hint="run `roonctl browse` on the item to see its available actions",
        )
        action_pool = [_title(item) for item in _action_candidates(actions_level.items)]
    else:
        chosen = choose_action(level.items, None)
        if chosen.get("hint") == "action_list":
            actions_level = browser.enter(chosen)
            chosen = choose_action(actions_level.items, None)
            action_pool = [_title(item) for item in _action_candidates(actions_level.items)]
        else:
            action_pool = [_title(item) for item in _action_candidates(level.items)]

    if dry_run:
        return PlayOutcome(
            item_title=title,
            item_key=item_key,
            action=_title(chosen),
            executed=False,
            dry_run=True,
            actions=action_pool,
            leaf=leaf,
        )

    selected = service.browse(
        hierarchy=hierarchy,
        item_key=chosen.get("item_key"),
        zone_or_output_id=zone_or_output_id,
    )
    raise_for_browse_error(selected)
    return PlayOutcome(
        item_title=title,
        item_key=item_key,
        action=_title(chosen),
        executed=True,
        dry_run=False,
        actions=action_pool,
        leaf=leaf,
    )


def find_item_action(
    browser: Browser,
    level: Level,
    action_name: str,
    *,
    hint: str,
) -> tuple[BrowseItem, Level]:
    """Find a named action in a level, opening the action_list menus it may hide in.

    An album's browse level starts with a ``Play Album`` action_list (Play Now, Add
    Next, Queue, Start Radio) followed by its tracks. The requested action is often
    one level down, so open the action_lists in order, bounded, before giving up.
    """
    try:
        chosen, _ = match_one(
            action_name,
            _action_candidates(level.items),
            key=_title,
            kind="action",
            describe=describe_item,
            hint=hint,
        )
        return chosen, level
    except NotFoundError as exc:
        failure = exc
    expandable = [item for item in _action_candidates(level.items) if item.get("hint") == "action_list"]
    for candidate in expandable[:SEARCH_MAX_ACTION_HOPS]:
        expanded = browser.enter(candidate)
        try:
            chosen, _ = match_one(
                action_name,
                _action_candidates(expanded.items),
                key=_title,
                kind="action",
                describe=describe_item,
                hint=hint,
            )
            return chosen, expanded
        except NotFoundError:
            # Put the source level back before trying the next candidate; a key from
            # the source list is not valid while a sibling menu is open.
            browser.pop(1)
            continue
    raise failure


def run_action(
    service: BrowseService,
    item_key: str,
    action_name: str,
    *,
    zone_or_output_id: str | None = None,
    dry_run: bool = False,
    hierarchy: str = "browse",
) -> PlayOutcome:
    """Run a named action on an item (queue, add next, start radio, ...)."""
    browser = Browser(service, hierarchy, zone_or_output_id=zone_or_output_id)
    result = service.browse(hierarchy=hierarchy, item_key=item_key, zone_or_output_id=zone_or_output_id)
    raise_for_browse_error(result)
    level = browser.load_all(limit=DEFAULT_PAGE_SIZE)
    title = level.listing.get("title") or ""
    leaf = is_action_menu(level.items)
    action_hint = "run `roonctl browse` on the item to see its available actions"
    chosen, level = find_item_action(browser, level, action_name, hint=action_hint)
    if chosen.get("hint") != "action":
        raise UnsupportedError(
            f"{action_name!r} is not an executable action",
            code="not_an_action",
            details={"hint": chosen.get("hint")},
        )
    if not dry_run:
        selected = service.browse(
            hierarchy=hierarchy,
            item_key=chosen.get("item_key"),
            zone_or_output_id=zone_or_output_id,
        )
        raise_for_browse_error(selected)
    return PlayOutcome(
        item_title=title,
        item_key=item_key,
        action=_title(chosen),
        executed=not dry_run,
        dry_run=dry_run,
        actions=[_title(item) for item in _action_candidates(level.items)],
        leaf=leaf,
    )


@dataclass(frozen=True)
class SearchPlan:
    """The executable action a search query resolves to, and how it was reached."""

    query: str
    item_title: str
    action: BrowseItem
    available: list[str]
    path: list[str]
    visited: list[str]
    # The title of the browse level that holds the action, and whether that level is a
    # pure action menu (a track) rather than a page that still lists children (an
    # album). ``execute_search_plan`` re-reads that level before selecting anything,
    # and the post-action check compares the played item only when it is a leaf.
    level_title: str = ""
    leaf: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "query": self.query,
            "item": self.item_title,
            "action": _title(self.action),
            "item_key": self.action.get("item_key"),
            "available_actions": self.available,
            "search_path": self.path,
            "visited": self.visited,
        }
        if self.warnings:
            payload["warnings"] = list(self.warnings)
        return payload


def _search_words(query: str) -> list[str]:
    """The distinctive words of a query: folded, punctuation split, four letters up."""
    words: list[str] = []
    for word in re.split(r"[^0-9a-z]+", fold_name(query)):
        if len(word) >= SEARCH_WORD_MIN_LENGTH and word not in words:
            words.append(word)
    return words


def _item_words(item: BrowseItem) -> list[str]:
    text = f"{fold_name(_title(item))} {fold_name(item.get('subtitle') or '')}"
    return [word for word in re.split(r"[^0-9a-z]+", text) if word]


def _edit_distance(left: str, right: str) -> int:
    """Levenshtein distance between two folded words."""
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, start=1):
        current = [i]
        for j, right_char in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (left_char != right_char),
                )
            )
        previous = current
    return previous[-1]


def _word_matches(word: str, haystack: set[str]) -> bool:
    """A query word appears, or is one typo away from a word in the result.

    Roon corrects misspellings ("beetles" finds The Beatles), and a corrected hit is
    still our result. One edit is allowed on words of five letters or more.
    """
    if word in haystack:
        return True
    for candidate in haystack:
        if word in candidate:
            return True
        if len(word) >= 5 and abs(len(word) - len(candidate)) <= 1 and _edit_distance(word, candidate) <= 1:
            return True
    return False


def search_results_match_query(query: str, items: Sequence[BrowseItem]) -> bool:
    """True when the Core's search list looks like it belongs to this query.

    Roon's search engine is Core-wide, so a concurrent search from another client can
    land in the list we receive while the list subtitle still echoes our query. The
    rows are the only evidence: every distinctive word of the query must appear in
    one result row (title or subtitle), allowing one typo per word for the Core's own
    spelling correction. Category groups are skipped because their titles are Roon's
    own labels, not results.
    """
    words = _search_words(query)
    if not words:
        return True
    for item in items:
        if _is_category(_title(item)):
            continue
        haystack = set(_item_words(item))
        if all(_word_matches(word, haystack) for word in words):
            return True
    return False


def _is_no_results(items: Sequence[BrowseItem]) -> bool:
    """The Core's empty-search row is a single item titled ``No Results``."""
    return any(fold_name(_title(item)) == "no results" for item in items)


def load_search_results(
    service: BrowseService,
    query: str,
    *,
    zone_or_output_id: str | None = None,
    browser: Browser | None = None,
) -> tuple[Browser, Level]:
    """Load the Core's search list for ``query``, refusing a list that is not ours.

    Roon's search engine is Core-wide, so a concurrent search can land in the list we
    receive while ``list.subtitle`` still echoes our query. The rows are the only
    evidence: a list that does not carry the query's distinctive words is retried
    briefly, then refused with ``search_results_unrelated``. An empty list is retried
    too, because the Core answers No Results while its engine is busy, and reported as
    ``no_search_results`` only when it stays empty.

    Every caller that acts on search results loads through here, so the guard cannot
    be present on one command and missing on another.
    """
    browser = browser or Browser(service, "search", zone_or_output_id=zone_or_output_id)
    returned: list[str] = []
    empty = False
    for attempt in range(SEARCH_SETTLE_ATTEMPTS):
        browser.reset(input_text=query)
        level = browser.load_all()
        if search_results_match_query(query, level.items):
            return browser, level
        empty = _is_no_results(level.items)
        returned = [_title(item) for item in level.items if not _is_category(_title(item))]
        if attempt + 1 < SEARCH_SETTLE_ATTEMPTS:
            time.sleep(SEARCH_SETTLE_DELAY)
    if empty:
        raise NotFoundError(
            "no_search_results",
            f"the Core found nothing for {query!r}",
            hint="check the spelling, retry, or browse to the item by path",
            details={"query": query, "attempts": SEARCH_SETTLE_ATTEMPTS},
        )
    raise NotFoundError(
        "search_results_unrelated",
        f"the Core returned search results that do not match {query!r}",
        hint="another client's search replaced the Core's shared search list; retry, "
        "or reach the item with a browse path",
        details={"query": query, "returned": returned, "attempts": SEARCH_SETTLE_ATTEMPTS},
    )


def is_action_menu(items: Sequence[BrowseItem]) -> bool:
    """True when a level holds only actions and no child lists."""
    hints = {item.get("hint") for item in items}
    return "action" in hints and not ({"list", "action_list"} & hints)


def _fallback_hit(items: Sequence[BrowseItem], category: str | None) -> BrowseItem | None:
    """The top hit when the requested group is missing, for ``--type track`` only.

    A hit that is an action list or an action is a single playable item, so treating
    it as the track is safe. An album or artist hit is a list, so it is not a track
    and the caller must not pretend it is.
    """
    if (category or "").casefold() != "track":
        return None
    for item in items:
        if _is_category(_title(item)):
            continue
        if item.get("hint") in {"action_list", "action"}:
            return item
    return None


def _category_title(value: str) -> str:
    return SEARCH_CATEGORIES.get(value.casefold(), value)


def _is_category(title: str) -> bool:
    folded = title.casefold()
    return any(folded == category.casefold() for category in SEARCH_CATEGORIES.values())


def _find_action(items: Sequence[BrowseItem], name: str) -> BrowseItem | None:
    """A tolerant title match restricted to executable actions."""
    folded = name.strip().casefold()
    candidates = [item for item in _action_candidates(items) if item.get("hint") == "action"]
    for predicate in (
        lambda title: title == folded,
        lambda title: title.startswith(folded),
        lambda title: folded in title,
    ):
        matches = [item for item in candidates if predicate(_title(item).casefold())]
        if matches:
            return matches[0]
    return None


class _BrowseStack:
    """The live browse depth for one connection, so a failed branch can be undone."""

    def __init__(self, browser: Browser, level: Level) -> None:
        self.browser = browser
        self.level = level
        self.depth = 0

    def enter(self, item: BrowseItem) -> Level:
        self.level = self.browser.enter(item)
        self.depth += 1
        return self.level

    def pop_to(self, depth: int) -> None:
        if self.depth <= depth:
            return
        self.browser.pop(self.depth - depth)
        self.depth = depth
        self.level = self.browser.load_all()


@dataclass
class _Budget:
    """The remaining item expansions a search walk may spend.

    A mutable counter object rather than a one-element list: the intent is visible at
    the call site and cannot be mistaken for a batch of values.
    """

    remaining: int

    def spend(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


def _make_plan(
    stack: _BrowseStack,
    titles: Sequence[str],
    entity: str | None,
    chosen: BrowseItem,
    available: list[str],
    *,
    self_menu: bool,
) -> SearchPlan:
    """Build a plan for an action found at the current browse level."""
    return SearchPlan(
        query="",
        item_title=entity or _title(chosen),
        action=chosen,
        available=available,
        path=_plan_path(titles, entity),
        visited=[],
        level_title=str(stack.level.listing.get("title") or ""),
        leaf=self_menu and is_action_menu(stack.level.items),
    )


SEARCH_MAX_ACTION_LISTS = 3


def _is_play_action(title: str) -> bool:
    """True for an action that starts content, not for Shuffle or Start Radio."""
    folded = title.strip().casefold()
    return folded in PLAY_ACTION_TITLES or (folded.startswith("play ") and "radio" not in folded)


def _plan_path(titles: Sequence[str], entity: str | None) -> list[str]:
    if titles:
        return list(titles)
    return [entity] if entity else []


def _plan_actions(
    stack: _BrowseStack,
    titles: Sequence[str],
    entity: str | None,
    action_name: str | None,
    self_menu: bool = False,
) -> SearchPlan | None:
    """Try the current level's own actions; leave the stack where the action lives."""
    candidates = _action_candidates(stack.level.items)
    if not candidates:
        return None
    available = [_title(item) for item in candidates]
    if action_name is not None:
        chosen = _find_action(stack.level.items, action_name)
        if chosen is None:
            return None
        return _make_plan(stack, titles, entity, chosen, available, self_menu=self_menu)
    return _plan_play(stack, titles, entity, self_menu=self_menu)


def _plan_play(
    stack: _BrowseStack,
    titles: Sequence[str],
    entity: str | None,
    hops: int = 0,
    self_menu: bool = False,
) -> SearchPlan | None:
    """Find a real play action, preferring an album/artist page over its first track.

    An artist's Play Artist list may offer only Shuffle and Start Radio; a track row
    is an action_list whose child is the same track again. Descend play-like lists
    first, then other action lists, so ``play`` never mistakes Shuffle for a play.

    ``self_menu`` records that this level was reached by entering the item itself (a
    track row whose action_list repeats its own title), so a play from here puts that
    very track on the zone; an album's Play Album menu starts one of its tracks.
    """
    candidates = _action_candidates(stack.level.items)
    playable = [item for item in candidates if item.get("hint") == "action" and _is_play_action(_title(item))]
    if playable:
        return _make_plan(
            stack,
            titles,
            entity,
            playable[0],
            [_title(item) for item in candidates],
            self_menu=self_menu,
        )
    if hops >= SEARCH_MAX_ACTION_HOPS:
        return None
    start = stack.depth
    expandable = [item for item in candidates if item.get("hint") == "action_list"]
    ordered = sorted(expandable, key=lambda item: 0 if _is_play_action(_title(item)) else 1)
    for item in ordered[:SEARCH_MAX_ACTION_LISTS]:
        title = _title(item)
        entered = entity or title
        stack.enter(item)
        plan = _plan_play(stack, titles, entered, hops + 1, self_menu=fold_name(title) == fold_name(entered))
        if plan is not None:
            return plan
        stack.pop_to(start)
    return None


def _explore(
    stack: _BrowseStack,
    titles: Sequence[str],
    entity: str | None,
    visited: list[str],
    action_name: str | None,
    budget: _Budget,
    self_menu: bool = False,
) -> SearchPlan | None:
    depth = stack.depth
    if budget.remaining <= 0 or depth > SEARCH_MAX_DEPTH:
        return None
    visited.append(str(stack.level.listing.get("title") or ""))
    plan = _plan_actions(stack, titles, entity, action_name, self_menu=self_menu)
    if plan is not None:
        return replace(plan, visited=visited)

    for item in stack.level.items:
        if budget.remaining <= 0 or depth >= SEARCH_MAX_DEPTH:
            break
        hint = item.get("hint")
        if hint == "list":
            if depth == 0 and _is_category(_title(item)):
                continue
        elif hint != "action_list" or action_name is None:
            continue
        title = _title(item)
        stack.enter(item)
        if not budget.spend():
            return None
        child_titles = [*titles, title] if hint == "list" else list(titles)
        child_entity = title if hint == "list" else (entity or title)
        child_self = False if hint == "list" else fold_name(title) == fold_name(child_entity)
        plan = _explore(stack, child_titles, child_entity, visited, action_name, budget, self_menu=child_self)
        if plan is not None:
            return replace(plan, visited=visited)
        stack.pop_to(depth)
    return None


def plan_search_action(
    service: BrowseService,
    query: str,
    *,
    zone_or_output_id: str | None = None,
    category: str | None = None,
    action_name: str | None = None,
) -> SearchPlan:
    """Drill from a search query to an executable action, in one browse session.

    The Core returns search hits as lists; an album or artist has to be entered, and
    sometimes entered again, before its action list (Play Album, Play Artist) appears.
    When an action is named we keep looking across the hit's children until a level
    offers it, because an artist offers Start Radio but a track does not offer Queue.

    The result list is checked against the query before anything is planned: Roon's
    search engine is shared by every client, so an unrelated list can arrive with our
    query in its subtitle. A foreign list is retried, then refused; it is never
    resolved into an action.
    """
    browser, level = load_search_results(service, query, zone_or_output_id=zone_or_output_id)
    category_name = _category_title(category) if category is not None else None
    stack = _BrowseStack(browser, level)
    warnings: list[str] = []
    if category_name is not None:
        wanted = category_name.casefold()
        match = next((item for item in stack.level.items if _title(item).casefold() == wanted), None)
        if match is None:
            match = _fallback_hit(stack.level.items, category)
            if match is None:
                raise NotFoundError(
                    "search_category_not_found",
                    f"the search results for {query!r} have no {category_name} group",
                    hint="run `roonctl search` to see the groups the Core returned, or drop --type",
                    details={
                        "query": query,
                        "type": category,
                        "groups": [title for title in map(_title, stack.level.items) if _is_category(title)],
                    },
                )
            warnings.append(f"the Core returned no {category_name} group; resolved the top result instead")
        stack.enter(match)
    visited: list[str] = []
    plan = _explore(stack, [], None, visited, action_name, _Budget(SEARCH_MAX_NODES))
    if plan is None:
        raise NotFoundError(
            "search_no_playable_item",
            f"no playable item in the search results for {query!r}",
            hint="run `roonctl search` to see the result groups, then use a browse path",
            details={"query": query, "type": category, "action": action_name, "visited": visited},
        )
    return replace(plan, query=query, warnings=warnings)


def _revalidate_action(service: BrowseService, plan: SearchPlan, zone_or_output_id: str) -> BrowseItem:
    """Re-read the plan's level and return its action with a key valid right now.

    Item keys belong to the browse session that produced them, and the Core's search
    list can change under a caller. Reloading the level proves it still shows the
    planned item and yields fresh keys; the action is then re-found by title, so a
    level that moved on fails here instead of selecting an unrelated row.
    """
    browser = Browser(service, "search", zone_or_output_id=zone_or_output_id)
    level = browser.load_all()
    title = str(level.listing.get("title") or "")
    if title and plan.level_title and fold_name(title) != fold_name(plan.level_title):
        raise NotFoundError(
            "search_stack_changed",
            f"the browse level changed before the action ran (expected {plan.level_title!r}, found {title!r})",
            hint="the Core's shared browse session moved on; retry the command",
            details={"expected": plan.level_title, "found": title, "item": plan.item_title},
        )
    wanted = fold_name(_title(plan.action))
    for item in level.items:
        if item.get("hint") == "action" and fold_name(_title(item)) == wanted:
            return item
    available = [_title(item) for item in level.items if item.get("hint") == "action"]
    raise NotFoundError(
        "search_action_missing",
        f"{_title(plan.action)!r} is no longer offered for {plan.item_title!r}",
        hint="the item's action list changed; re-run the command",
        details={"item": plan.item_title, "action": _title(plan.action), "available_actions": available},
    )


def execute_search_plan(
    service: BrowseService,
    plan: SearchPlan,
    *,
    zone_or_output_id: str,
    dry_run: bool,
) -> PlayOutcome:
    """Select the planned action's item key; read-only when ``dry_run`` is set."""
    action = _revalidate_action(service, plan, zone_or_output_id)
    if not dry_run:
        result = service.browse(
            hierarchy="search",
            item_key=action.get("item_key"),
            zone_or_output_id=zone_or_output_id,
        )
        raise_for_browse_error(result)
    return PlayOutcome(
        item_title=plan.item_title,
        item_key=action.get("item_key"),
        action=_title(action),
        executed=not dry_run,
        dry_run=dry_run,
        actions=plan.available,
        search_path=plan.path,
        warnings=list(plan.warnings),
        leaf=plan.leaf,
    )


AMBIGUOUS_ITEM_HINT = (
    "add --match-subtitle TEXT to pick by its artist line, or replace the title with "
    "--match-title TEXT and add --index N to pick its zero-based position among the matches"
)


def find_item(
    service: BrowseService,
    path: Sequence[str],
    *,
    zone_or_output_id: str | None = None,
    selector: ItemSelector | None = None,
    warnings: list[str] | None = None,
) -> BrowseItem:
    """Return exactly one item from a browse path.

    Without a selector, the last path element is a title to match. With
    ``selector.index``, the whole path descends and the index picks from the filtered
    level, so two same-titled rows can be addressed without a session-scoped key.
    Field filters narrow the final level before either choice.
    """
    selector = selector or ItemSelector()
    if not path and selector.index is None:
        raise UsageError("an item path is required", hint="pass titles, or use --item-key")
    browser = Browser(service, "browse", zone_or_output_id=zone_or_output_id)
    browser.reset()
    level = browser.load_complete()
    if selector.index is not None:
        descend: Sequence[str] = path
        name: str | None = None
    elif path:
        descend = path[:-1]
        name = path[-1]
    else:  # pragma: no cover - guarded above
        descend = ()
        name = None
    for position, element in enumerate(descend):
        # With --index the whole path is a container path, so the last element is
        # matched against the level rather than selected: a title shared by two rows
        # cannot be descended into, and the fix is a match filter plus the index.
        last = position == len(descend) - 1
        hint = (
            AMBIGUOUS_ITEM_HINT
            if last and selector.index is not None
            else "run `roonctl browse` to see the current level"
        )
        item, _matched = match_one(
            element,
            level.items,
            key=lambda entry: entry.get("title", ""),
            kind="item",
            describe=describe_item,
            hint=hint,
        )
        level = browser.enter(item, complete=True)
    return selector.select(
        level.items,
        name=name,
        kind="item",
        describe=describe_item,
        hint=AMBIGUOUS_ITEM_HINT,
        context={"path": list(path)},
        warnings=warnings,
    )
