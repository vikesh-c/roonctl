"""Search resolution: a shared Core search list must never become an action."""

from __future__ import annotations

from typing import Any, cast

import pytest

from roonctl.browsing import (
    Browser,
    Level,
    SearchPlan,
    _revalidate_action,
    choose_action,
    execute_search_plan,
    find_item_action,
    library,
    play_item,
    run_action,
    search_results_match_query,
)
from roonctl.errors import NotFoundError, RefusedError, UnsupportedError
from roonctl.filters import FieldPattern, ItemFilter
from roonctl.models import BrowseItem
from roonctl.services import BrowseService

from .fake_core import node, play_actions

QUERY = "test title"


def _item(title: str, subtitle: str = "", hint: str = "action_list") -> BrowseItem:
    return cast(BrowseItem, {"title": title, "subtitle": subtitle, "hint": hint, "item_key": f"key-{title}"})


def _action(title: str, key: str = "key-action") -> BrowseItem:
    return cast(BrowseItem, {"title": title, "hint": "action", "item_key": key})


def _plan(action_title: str = "Queue") -> SearchPlan:
    return SearchPlan(
        query=QUERY,
        item_title="Test Track (Remastered 1995)",
        action=_action(action_title, key="key-plan"),
        available=["Play Now", "Add Next", "Queue", "Start Radio"],
        path=["Test Track (Remastered 1995)"],
        visited=["Tracks", "Test Track (Remastered 1995)"],
        level_title="Test Track (Remastered 1995)",
        leaf=True,
    )


class _LevelService:
    """A BrowseService whose current level is whatever the test last set."""

    def __init__(self, level: dict[str, Any]) -> None:
        self.level = level

    def load(
        self, *, hierarchy: str, offset: int = 0, count: int = 100
    ) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
        items = self.level["items"]
        listing = {"title": self.level["title"], "count": len(items), "level": 1}
        return items[offset : offset + count], listing, offset


def test_a_full_query_match_is_accepted() -> None:
    items = [_item("Christmas Tree Farm (Old Timey Version)", "Taylor Swift, Lawrence Johnson")]
    assert search_results_match_query("Christmas Tree Farm Taylor Swift", items)


def test_another_clients_rows_are_rejected() -> None:
    """The live defect: our query in the subtitle, someone else's tracks in the list."""
    items = [_item("Lay Low", "Lil Skies"), _item("Something Stupid", "Frank Sinatra")]
    assert not search_results_match_query(QUERY, items)


def test_the_wrong_artist_version_is_rejected() -> None:
    wrong = [_item("White Christmas", "Christmas Party Allstars")]
    right = [_item("White Christmas", "Bing Crosby")]
    assert not search_results_match_query("White Christmas Bing Crosby", wrong)
    assert search_results_match_query("White Christmas Bing Crosby", right)


def test_short_words_do_not_have_to_match() -> None:
    assert search_results_match_query("test title", [_item("Test Title", "Test Artist")])


def test_a_corrected_spelling_still_counts() -> None:
    """Roon fixes "beetles" to The Beatles; the corrected hit is still our result."""
    assert search_results_match_query("beetles hey jude", [_item("Hey Jude (Remastered 2009)", "The Beatles")])


def test_a_typo_does_not_excuse_a_foreign_list() -> None:
    assert not search_results_match_query("beetles hey jude", [_item("Lay Low", "Lil Skies")])


def test_category_labels_are_not_evidence() -> None:
    """A "Tracks" group row is Roon's label, not a result for a query about tracks."""
    items = [
        {"title": "Tracks", "subtitle": "31 Results", "hint": "list", "item_key": "key-tracks"},
        _item("Lay Low", "Lil Skies"),
    ]
    assert not search_results_match_query("tracks", items)


def test_revalidate_returns_the_fresh_key_for_the_planned_action() -> None:
    service = _LevelService(
        {
            "title": "Test Track (Remastered 1995)",
            "items": [_action("Play Now", "new-play"), _action("Queue", "new-queue")],
        }
    )
    chosen = _revalidate_action(cast(BrowseService, service), _plan("Queue"), "zone-living")
    assert chosen["item_key"] == "new-queue"


def test_revalidate_refuses_a_level_that_moved_on() -> None:
    service = _LevelService({"title": "Lay Low", "items": [_action("Queue", "foreign")]})
    with pytest.raises(NotFoundError) as excinfo:
        _revalidate_action(cast(BrowseService, service), _plan("Queue"), "zone-living")
    assert excinfo.value.code == "search_stack_changed"


def test_revalidate_refuses_a_level_without_the_action() -> None:
    service = _LevelService(
        {
            "title": "Test Track (Remastered 1995)",
            "items": [_action("Play Now", "new-play")],
        }
    )
    with pytest.raises(NotFoundError) as excinfo:
        _revalidate_action(cast(BrowseService, service), _plan("Queue"), "zone-living")
    assert excinfo.value.code == "search_action_missing"


def test_execute_refuses_before_browsing_when_the_level_moved() -> None:
    class _Service(_LevelService):
        def __init__(self, level: dict[str, Any]) -> None:
            super().__init__(level)
            self.browsed: list[dict[str, Any]] = []

        def browse(self, **kwargs: Any) -> dict[str, Any]:
            self.browsed.append(kwargs)
            return {"action": "list"}

    service = _Service({"title": "Lay Low", "items": [_action("Queue", "foreign")]})
    with pytest.raises(NotFoundError):
        execute_search_plan(
            cast(BrowseService, service), _plan("Queue"), zone_or_output_id="zone-living", dry_run=False
        )
    assert service.browsed == []


def test_a_played_track_row_is_a_leaf_and_an_album_menu_is_not() -> None:
    """The leaf flag decides whether the post-action check expects this exact title."""
    from roonctl.browsing import is_action_menu

    assert is_action_menu([node("a", "Play Now", "action"), node("b", "Queue", "action")])
    assert not is_action_menu([node("c", "Play Album", "action_list", children=play_actions("act-x"))])


class _TreeBrowse:
    """A BrowseService whose levels are keyed by the item_key that opened them."""

    def __init__(self, levels: dict[str | None, list[BrowseItem]]) -> None:
        self.levels = levels
        self.key: str | None = None
        self.browse_calls: list[dict[str, Any]] = []

    def browse(self, **kwargs: Any) -> dict[str, Any]:
        self.browse_calls.append(kwargs)
        if "pop_levels" in kwargs:
            self.key = None
        elif kwargs.get("item_key") is not None:
            self.key = str(kwargs["item_key"])
        else:
            self.key = None
        items = self.levels.get(self.key, [])
        return {"action": "list", "list": {"title": self.key or "Root", "count": len(items), "level": 1}}

    def load(
        self, *, hierarchy: str, offset: int = 0, count: int = 100
    ) -> tuple[list[BrowseItem], dict[str, Any], int]:
        items = self.levels.get(self.key, [])
        return items[offset : offset + count], {"title": self.key or "Root", "count": len(items)}, offset


def test_browser_load_reads_the_requested_window_and_stops_at_the_count() -> None:
    items = [cast(BrowseItem, {"title": f"Item {index}", "item_key": f"k{index}"}) for index in range(3)]
    browser = Browser(cast(BrowseService, _TreeBrowse({None: items})), "browse", page_size=2)
    assert [item["title"] for item in browser.load(limit=1).items] == ["Item 0"]
    assert [item["title"] for item in browser.load().items] == ["Item 0", "Item 1"]
    assert [item["title"] for item in browser.load_complete().items] == ["Item 0", "Item 1", "Item 2"]


def test_browser_enter_refuses_an_item_without_a_key() -> None:
    browser = Browser(cast(BrowseService, _TreeBrowse({})), "browse")
    with pytest.raises(NotFoundError) as excinfo:
        browser.enter(cast(BrowseItem, {"title": "No key", "hint": "list"}))
    assert excinfo.value.code == "item_not_selectable"


def test_browser_enter_returns_an_empty_level_for_a_message() -> None:
    service = _TreeBrowse({None: []})
    service.browse = lambda **_kwargs: {"action": "message", "message": "done", "list": {"title": "Done"}}  # type: ignore[method-assign]
    level = Browser(cast(BrowseService, service), "browse").enter(cast(BrowseItem, {"title": "Go", "item_key": "go"}))
    assert level.items == []
    assert level.listing.get("title") == "Done"


def test_browser_pop_with_zero_levels_does_nothing() -> None:
    service = _TreeBrowse({None: []})
    Browser(cast(BrowseService, service), "browse").pop(0)
    assert service.browse_calls == []


def test_browser_refuses_a_core_error() -> None:
    service = _TreeBrowse({})
    service.browse = lambda **_kwargs: {  # type: ignore[method-assign]
        "action": "message",
        "is_error": True,
        "message": "no such hierarchy",
    }
    with pytest.raises(RefusedError) as excinfo:
        Browser(cast(BrowseService, service), "nope").reset()
    assert excinfo.value.code == "browse_refused"


def test_library_reports_a_filter_that_matches_nothing() -> None:
    service = _TreeBrowse({None: []})
    with pytest.raises(NotFoundError) as excinfo:
        library(
            cast(BrowseService, service),
            "albums",
            item_filter=ItemFilter(includes=(FieldPattern("zzz"),)),
        )
    assert excinfo.value.code == "no_items_matched"
    assert excinfo.value.details["hierarchy"] == "albums"


def test_library_reports_a_match_that_matches_nothing() -> None:
    with pytest.raises(NotFoundError) as excinfo:
        library(cast(BrowseService, _TreeBrowse({None: []})), "albums", match="zzz")
    assert excinfo.value.code == "item_not_found"


def test_library_walks_a_path_before_filtering() -> None:
    library_item = cast(BrowseItem, {"title": "Library", "item_key": "library", "hint": "list"})
    service = _TreeBrowse({None: [library_item], "library": [library_item]})
    level = library(cast(BrowseService, service), "browse", path=["Library"], match="libr")
    assert [item["title"] for item in level.items] == ["Library"]


def test_choose_action_matches_a_requested_title() -> None:
    chosen = choose_action([_action("Play Now"), _action("Queue")], "Queue")
    assert chosen["title"] == "Queue"


def test_choose_action_prefers_an_explicit_play_action() -> None:
    menu = [_item("Play Album", hint="action_list"), _action("Queue"), _action("Play Now")]
    assert choose_action(menu, None)["title"] == "Play Now"
    assert choose_action([_item("Play Album", hint="action_list"), _action("Queue")], None)["title"] == "Play Album"


def test_choose_action_does_not_treat_radio_or_queue_as_play() -> None:
    for menu in ([_action("Queue"), _action("Play Radio")], [_action("Queue"), _action("Add Next")]):
        with pytest.raises(UnsupportedError) as excinfo:
            choose_action(menu, None)
        assert excinfo.value.code == "not_playable"
        assert excinfo.value.details["available_actions"] == [item["title"] for item in menu]


def test_choose_action_refuses_a_level_with_no_actions() -> None:
    with pytest.raises(UnsupportedError) as excinfo:
        choose_action([_item("Just a track", hint="list")], None)
    assert excinfo.value.code == "not_playable"
    assert excinfo.value.details["available_actions"] == []


def test_play_item_opens_an_action_list_and_plans_without_sending() -> None:
    service = _TreeBrowse(
        {
            "album-key": [_item("Play Album", hint="action_list")],
            "key-Play Album": [_action("Play Now")],
        }
    )
    outcome = play_item(
        cast(BrowseService, service),
        "album-key",
        zone_or_output_id="zone-living",
        dry_run=True,
        item_hint="list",
    )
    assert outcome.action == "Play Now"
    assert outcome.executed is False
    assert outcome.actions == ["Play Now"]


class _MenuBrowser:
    def __init__(self, menus: list[list[BrowseItem]]) -> None:
        self.menus = menus
        self.popped: list[int] = []

    def enter(self, _item: BrowseItem) -> Level:
        return Level(items=self.menus.pop(0))

    def pop(self, levels: int) -> None:
        self.popped.append(levels)


def test_find_item_action_opens_sibling_menus_and_restores_the_level() -> None:
    level = Level(items=[_item("First", hint="action_list"), _item("Second", hint="action_list")])
    browser = _MenuBrowser([[], [_action("Queue")]])
    chosen, expanded = find_item_action(cast(Browser, browser), level, "Queue", hint="look")
    assert chosen["title"] == "Queue"
    assert expanded.items == [_action("Queue")]
    assert browser.popped == [1]


def test_run_action_refuses_an_action_menu_title() -> None:
    service = _TreeBrowse({"item": [cast(BrowseItem, {"title": "Play Album", "hint": "action_list"})]})
    with pytest.raises(UnsupportedError) as excinfo:
        run_action(cast(BrowseService, service), "item", "Play Album")
    assert excinfo.value.code == "not_an_action"


def test_run_action_plans_a_named_action_without_sending() -> None:
    action = _action("Queue", "queue-key")
    service = _TreeBrowse({"item": [action]})
    outcome = run_action(cast(BrowseService, service), "item", "Queue", dry_run=True)
    assert outcome.action == "Queue"
    assert outcome.executed is False
    assert [call for call in service.browse_calls if call.get("item_key") == "queue-key"] == []


def test_search_plan_to_dict_reports_the_path_and_warnings() -> None:
    plan = SearchPlan(
        query=QUERY,
        item_title="Test Track",
        action=_action("Queue", "key-plan"),
        available=["Queue"],
        path=["Tracks", "Test Track"],
        visited=["Tracks"],
        warnings=["a warning"],
    )
    payload = plan.to_dict()
    assert payload["search_path"] == ["Tracks", "Test Track"]
    assert payload["warnings"] == ["a warning"]
    assert payload["item_key"] == "key-plan"


def test_a_word_inside_a_longer_word_counts_and_a_later_row_can_match() -> None:
    items = [_item("Lay Low", "Lil Skies"), _item("Hey Jude", "The Beatles")]
    assert search_results_match_query("beatle jude", items)
