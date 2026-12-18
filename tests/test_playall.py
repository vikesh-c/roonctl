"""play-all planning: filter, order, inspect, and the action modes."""

from __future__ import annotations

import random
from typing import Any

import pytest

from roonctl.browsing import Level
from roonctl.errors import NotFoundError, UnsupportedError, UsageError
from roonctl.filters import FieldPattern, ItemFilter
from roonctl.models import BrowseItem
from roonctl.playall import PlayAllPlan, execute_play_all, find_category, plan_play_all


def _item(key: str, title: str, subtitle: str = "", hint: str = "action_list") -> BrowseItem:
    return {"title": title, "subtitle": subtitle, "hint": hint, "item_key": key}


def _actions(prefix: str, *names: str) -> Level:
    return Level(items=[_item(f"{prefix}-{name.lower()}", name, hint="action") for name in names])


class StubBrowser:
    """The Browser calls play-all makes: attribute hierarchy, enter, and pop."""

    hierarchy = "browse"

    def __init__(self, levels: dict[str, Level]) -> None:
        self.levels = levels
        self.depth = 0
        self.enters = 0
        self.service = RecordingService()

    def enter(self, item: BrowseItem, complete: bool = False) -> Level:
        self.depth += 1
        self.enters += 1
        return self.levels[item["item_key"]]

    def pop(self, levels: int) -> None:
        self.depth = max(0, self.depth - levels)


ITEMS = [
    _item("k1", "One", "Artist A"),
    _item("k2", "Two", "Artist B"),
    _item("k3", "Three", "Artist A"),
    _item("k4", "Four", "Artist A"),
    _item("k5", "Jazz FM", hint="action"),
    _item("k6", "Albums", hint="list"),
]
LEVELS = {
    "k1": _actions("k1", "Play Now", "Queue"),
    "k2": _actions("k2", "Play Now", "Queue", "Add Next"),
    "k3": _actions("k3", "Play Now"),
    "k4": _actions("k4", "Play Now", "Queue", "Add Next"),
    "k5": _actions("k5", "Play Now"),
    "k6": Level(items=[_item("sub1", "Inner Album", hint="list")]),
    "k7": _actions("k7", "Queue"),
}


def _stub(levels: dict[str, Level] = LEVELS) -> Any:
    return StubBrowser(levels)


def _plan(**kwargs: object) -> PlayAllPlan:
    return plan_play_all(StubBrowser(LEVELS), Level(items=ITEMS), ItemFilter(), **kwargs)  # type: ignore[arg-type]


def test_plan_keeps_source_order_and_reports_positions() -> None:
    plan = _plan()
    assert [item.title for item in plan.items] == ["One", "Two", "Three", "Four", "Jazz FM", "Albums"]
    assert plan.items[0].position == 0
    assert plan.items[4].position == 4


def test_non_playable_rows_are_reported_not_dropped() -> None:
    plan = _plan()
    reasons = {item.title: item.reason for item in plan.skipped}
    assert reasons["Jazz FM"] == "item_is_action"
    assert reasons["Albums"] == "container"
    assert not plan.complete


def test_missing_queue_action_skips_an_item() -> None:
    plan = _plan()
    three = next(item for item in plan.items if item.title == "Three")
    assert three.playable is False
    assert three.reason == "action_not_found"
    assert three.action is None


def test_shuffle_uses_the_supplied_rng_and_covers_every_match() -> None:
    expected = ["One", "Two", "Three", "Four", "Jazz FM", "Albums"]
    random.Random(7).shuffle(expected)  # noqa: S311 - deterministic test shuffle, not cryptography
    plan = _plan(shuffle=True, rng=random.Random(7))  # noqa: S311 - mirrors the assertion above
    assert [item.title for item in plan.items] == expected
    assert plan.matched == 6


def test_limit_applies_after_shuffle() -> None:
    plan = _plan(limit=2, shuffle=False)
    assert [item.title for item in plan.items] == ["One", "Two"]
    assert plan.matched == 6
    assert len(plan.items) == 2


def test_queue_mode_marks_items_without_queue_as_skipped() -> None:
    plan = _plan(action="Queue")
    assert plan.mode == "queue"
    assert [item.title for item in plan.items if item.playable] == ["One", "Two", "Four"]
    assert {item.reason for item in plan.skipped if item.title not in {"Jazz FM", "Albums"}} == {"action_not_found"}


def test_add_next_mode_selects_the_add_next_action() -> None:
    plan = _plan(action="Add Next")
    assert plan.mode == "add-next"
    assert plan.items[1].action == "Add Next"


def test_documented_hyphenated_modes_are_accepted() -> None:
    assert _plan(action="add-next").mode == "add-next"
    assert _plan(action="play-now-then-queue").mode == "play-now-then-queue"
    assert _plan(action="Play Now Then Queue").mode == "play-now-then-queue"


def test_unknown_mode_is_a_usage_error() -> None:
    with pytest.raises(UsageError) as excinfo:
        _plan(action="Shuffle")
    assert excinfo.value.code == "usage"


def test_filters_narrow_the_matched_set_before_limit() -> None:
    item_filter = ItemFilter(includes=(FieldPattern("artist a", field="subtitle"),))
    plan = plan_play_all(StubBrowser(LEVELS), Level(items=ITEMS), item_filter, limit=2)
    assert plan.matched == 3
    assert [item.title for item in plan.items] == ["One", "Three"]


def test_no_match_is_not_found_with_the_available_fields() -> None:
    item_filter = ItemFilter(includes=(FieldPattern("nobody"),))
    with pytest.raises(NotFoundError) as excinfo:
        plan_play_all(StubBrowser(LEVELS), Level(items=ITEMS), item_filter)
    assert excinfo.value.code == "no_items_matched"
    assert "subtitle" in excinfo.value.details["available_fields"]


class RecordingService:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def browse(self, *, hierarchy: str, item_key: str, zone_or_output_id: str | None) -> dict:
        self.keys.append(item_key)
        return {}


def test_execute_queues_after_play_now_in_source_order() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=ITEMS), ItemFilter(), limit=2)
    execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert browser.service.keys == ["k1-play now", "k2-queue"]


def test_execute_add_next_inserts_in_reverse_so_the_first_track_ends_up_first() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=ITEMS), ItemFilter(), action="Add Next")
    execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert browser.service.keys == ["k4-add next", "k2-add next"]


def test_execute_refuses_when_nothing_is_playable() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=[_item("jazz", "Jazz FM", hint="action")]), ItemFilter())
    with pytest.raises(UnsupportedError) as excinfo:
        execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert excinfo.value.code == "not_playable"


def test_execute_refuses_when_the_first_item_is_not_playable() -> None:
    browser = _stub()
    items = [_item("k7", "Queue Only", "Artist A"), _item("k1", "One", "Artist A")]
    plan = plan_play_all(browser, Level(items=items), ItemFilter())
    with pytest.raises(UnsupportedError) as excinfo:
        execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert excinfo.value.code == "first_item_not_playable"


def test_find_category_picks_the_search_group() -> None:
    level = Level(items=[_item("albums", "Albums"), _item("tracks", "Tracks")])
    assert find_category(level, "track")["item_key"] == "tracks"


def test_find_category_reports_a_missing_group() -> None:
    with pytest.raises(NotFoundError) as excinfo:
        find_category(Level(items=[_item("albums", "Albums")]), "track")
    assert excinfo.value.code == "search_category_not_found"


def test_execute_refuses_when_no_item_can_be_queued() -> None:
    browser = _stub()
    level = Level(items=[_item("jazz", "Jazz FM", hint="action")])
    plan = plan_play_all(browser, level, ItemFilter(), action="Queue")
    with pytest.raises(UnsupportedError) as excinfo:
        execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert excinfo.value.code == "not_playable"


def test_planning_and_execution_leave_the_source_level_current() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=ITEMS), ItemFilter(), limit=2)
    assert browser.depth == 0
    execute_play_all(browser, plan, zone_or_output_id="zone-1")
    assert browser.depth == 0
    assert browser.enters == 4  # two for planning, then two more to reopen each menu


def test_execute_signals_the_play_now_landed_before_queueing() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=ITEMS), ItemFilter(), limit=2)
    seen: list[list[str]] = []

    def landed() -> None:
        seen.append(list(browser.service.keys))

    execute_play_all(browser, plan, zone_or_output_id="zone-1", first_landed=landed)
    assert seen == [["k1-play now"]]
    assert browser.service.keys == ["k1-play now", "k2-queue"]


def test_execute_does_not_signal_landed_for_a_pure_queue_run() -> None:
    browser = _stub()
    plan = plan_play_all(browser, Level(items=ITEMS), ItemFilter(), action="Queue", limit=2)
    seen: list[list[str]] = []
    execute_play_all(browser, plan, zone_or_output_id="zone-1", first_landed=lambda: seen.append([]))
    assert seen == []


def test_plan_reports_a_filter_that_matched_nothing() -> None:
    plan = plan_play_all(StubBrowser(LEVELS), Level(items=ITEMS), ItemFilter(excludes=(FieldPattern("nobody"),)))  # type: ignore[arg-type]
    assert plan.warnings == ["--exclude 'nobody' matched no item"]
    assert plan.to_dict()["warnings"] == plan.warnings


def _track_run(count: int) -> tuple[Any, PlayAllPlan]:
    """A plan of ``count`` playable tracks, each with its own action menu."""
    items = [_item(f"k{index}", f"Track {index}", "Artist A") for index in range(count)]
    levels = {item["item_key"]: _actions(item["item_key"], "Play Now", "Queue") for item in items}
    browser = StubBrowser(levels)
    return browser, plan_play_all(browser, Level(items=items), ItemFilter())


def test_execute_paces_queue_adds_in_batches() -> None:
    """A library-sized run must not fire every action as fast as the socket allows."""
    browser, plan = _track_run(25)
    sleeps: list[float] = []
    execute_play_all(browser, plan, zone_or_output_id="zone-1", sleep=sleeps.append)
    # Bursts of 10: a pause after items 10 and 20, none after the final burst.
    assert sleeps == [0.5, 0.5]
    assert len(browser.service.keys) == 25
    assert browser.service.keys[0] == "k0-play now"


def test_execute_does_not_pace_a_run_within_one_burst() -> None:
    browser, plan = _track_run(10)
    sleeps: list[float] = []
    execute_play_all(browser, plan, zone_or_output_id="zone-1", sleep=sleeps.append)
    assert sleeps == []
    assert len(browser.service.keys) == 10


def test_execute_honours_a_smaller_batch_size() -> None:
    browser, plan = _track_run(12)
    sleeps: list[float] = []
    execute_play_all(browser, plan, zone_or_output_id="zone-1", sleep=sleeps.append, batch_size=5)
    # Bursts of 5: pauses after items 5 and 10; the run ends inside the last burst.
    assert sleeps == [0.5, 0.5]


def test_plan_refuses_a_selection_above_the_queue_cap() -> None:
    """Above the cap the command fails before inspecting or acting on a single item."""
    from roonctl.playall import MAX_QUEUE_ITEMS

    count = MAX_QUEUE_ITEMS + 1
    items = [_item(f"k{index}", f"Track {index}", "Artist A") for index in range(count)]
    browser = StubBrowser({})
    with pytest.raises(UsageError) as excinfo:
        plan_play_all(browser, Level(items=items), ItemFilter())
    assert excinfo.value.code == "usage"
    assert excinfo.value.exit_code == 2
    assert f"--limit {MAX_QUEUE_ITEMS}" in str(excinfo.value.hint)
    assert browser.enters == 0
