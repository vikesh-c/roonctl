"""The shared post-action check: what counts as proof the zone took the action."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from roonctl.errors import UnsupportedError
from roonctl.models import NowPlaying, Zone
from roonctl.verify import QueueReader, full_queue, play_shows, queue_at_least, queue_grew, queue_holds


def _zone(state: str, line1: str = "", remaining: int = 0) -> Zone:
    now_playing: NowPlaying = {"three_line": {"line1": line1}} if line1 else {}
    return {"state": state, "now_playing": now_playing, "queue_items_remaining": remaining}


def test_a_leaf_play_must_name_its_track() -> None:
    zone = _zone("playing", "Test Title")
    assert play_shows(zone, title="Test Title", leaf=True) is None
    assert "not playing" in str(play_shows(zone, title="Test Album", leaf=True))


def test_a_leaf_play_does_not_accept_a_longer_title() -> None:
    """A different track whose title starts with the planned one is not the plan."""
    missing = play_shows(_zone("playing", "Rainy Day"), title="Rain", leaf=True)
    assert missing is not None and "not playing" in missing


def test_a_container_play_only_has_to_start() -> None:
    """An album names whichever track the Core chose, so any playback proves it."""
    assert play_shows(_zone("playing", "Test Title"), title="Test Album", leaf=False) is None
    assert play_shows(_zone("paused", "Test Title"), title="Test Album", leaf=False) is None
    assert "not started" in str(play_shows(_zone("stopped"), title="Test Album", leaf=False))


def test_queue_growth_needs_the_planned_number_of_items() -> None:
    assert queue_grew(_zone("playing", remaining=5), before_remaining=3, minimum=2) is None
    assert "grew by 1 of 2" in str(queue_grew(_zone("playing", remaining=4), before_remaining=3, minimum=2))


def test_queue_minimum_after_a_replacing_play() -> None:
    assert queue_at_least(_zone("playing", remaining=2), minimum=2) is None
    assert "holds 1 of 2" in str(queue_at_least(_zone("playing", remaining=1), minimum=2))


def test_queue_minimum_tolerates_rows_the_core_trimmed() -> None:
    """Roon trims the front of an oversized queue itself; a few rows short is not a failure."""
    assert queue_at_least(_zone("playing", remaining=248), minimum=250) is not None
    assert queue_at_least(_zone("playing", remaining=248), minimum=250, tolerance=2) is None
    # A queue emptied by something else still fails, tolerance or not.
    assert queue_at_least(_zone("playing", remaining=1), minimum=250, tolerance=50) is not None


def test_queue_growth_tolerates_rows_the_core_trimmed() -> None:
    zone = _zone("playing", remaining=110)
    assert "grew by 100 of 105" in str(queue_grew(zone, before_remaining=10, minimum=105))
    assert queue_grew(zone, before_remaining=10, minimum=105, tolerance=5) is None


def test_queue_titles_are_only_asserted_on_a_complete_window() -> None:
    assert queue_holds(["test title", "other track"], ["Other Track"]) is None
    assert queue_holds(["test title"], ["Other Track"]) == "Other Track"
    assert queue_holds(None, ["Other Track"]) is None
    assert queue_holds(["x"] * 200, ["Other Track"]) is None


def test_queue_holds_matches_the_whole_title() -> None:
    """A queued row whose title merely contains the plan is not the planned title."""
    assert queue_holds(["introduction"], ["Intro"]) == "Intro"
    assert queue_holds(["intro (remastered)"], ["Intro"]) == "Intro"


def test_queue_reader_is_lazy_and_closes_nothing_it_never_opened() -> None:
    class Transport:
        def __init__(self) -> None:
            self.subscriptions = 0

        def subscribe_queue(self, *_args):
            self.subscriptions += 1
            initial = SimpleNamespace(body={"items": [{"queue_item_id": 1, "three_line": {"line1": "Track"}}]})
            return SimpleNamespace(initial=initial, close=lambda: None)

    transport = Transport()
    reader = QueueReader(SimpleNamespace(transport=transport), "zone-living")
    reader.close()
    assert transport.subscriptions == 0
    assert reader.lines() == ["track"]
    assert transport.subscriptions == 1


class _QueueTransport:
    """A transport whose queue always returns a full window, up to ``count`` rows."""

    def __init__(self, count: int) -> None:
        self.count = count
        self.windows: list[int] = []

    def subscribe_queue(self, _zone_id: str, window: int, _handler):
        self.windows.append(window)
        items = [{"queue_item_id": index} for index in range(min(window, self.count))]
        initial = SimpleNamespace(body={"items": items})
        return SimpleNamespace(initial=initial, close=lambda: None)


def test_full_queue_sizes_the_first_read_from_the_core_count() -> None:
    transport = _QueueTransport(10)
    zone: Zone = {"zone_id": "zone-living", "display_name": "Zone One", "queue_items_remaining": 5}
    items = full_queue(SimpleNamespace(transport=transport), zone, floor=2, limit=100)
    assert len(items) == 10
    assert transport.windows == [6, 12]


def test_full_queue_refuses_a_queue_beyond_its_read_limit() -> None:
    transport = _QueueTransport(1000)
    zone: Zone = {"zone_id": "zone-living", "display_name": "Zone One", "queue_items_remaining": 5}
    with pytest.raises(UnsupportedError) as raised:
        full_queue(SimpleNamespace(transport=transport), zone, floor=2, limit=8)
    assert raised.value.code == "queue_too_large"
    assert transport.windows == [6, 8]
