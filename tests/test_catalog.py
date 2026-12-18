"""Finding the playing track among library rows, on the synthetic library."""

from __future__ import annotations

import pytest

from roonctl.catalog import TrackIndex, find_playing_track
from roonctl.errors import AmbiguousError, NotFoundError
from roonctl.models import BrowseItem

from .demo_library import DEMO_LIBRARY


def rows(*pairs: tuple[str, str]) -> list[BrowseItem]:
    return [
        {"title": title, "subtitle": credits, "item_key": f"k{i}", "hint": "action_list"}
        for i, (title, credits) in enumerate(pairs)
    ]


INDEX = TrackIndex(rows(*DEMO_LIBRARY.tracks))


def test_titles_are_found_whatever_their_packaging() -> None:
    assert [t.row["title"] for t in INDEX.titled("Wonderwall")] == ["Wonderwall (Remastered)", "Wonderwall"]
    assert [t.row["title"] for t in INDEX.titled("live forever")] == ["Live Forever - Remastered 2014"]
    assert INDEX.titled("Nothing Like It") == []


def test_the_playing_track_is_found_by_title_and_artist() -> None:
    row, copies = find_playing_track(INDEX, "Karma Police", "Radiohead")
    assert (row["title"], copies) == ("Karma Police", 1)


def test_a_remaster_in_the_playing_title_finds_the_library_row() -> None:
    row, _ = find_playing_track(INDEX, "Live Forever (2014 Remaster)", "Oasis")
    assert row["title"] == "Live Forever - Remastered 2014"


def test_the_whole_now_playing_artist_line_must_be_credited() -> None:
    row, _ = find_playing_track(INDEX, "Song 2", "Blur / Damon Albarn")
    assert row["title"] == "Song 2"
    with pytest.raises(NotFoundError):
        find_playing_track(INDEX, "Song 2", "Blur / Someone Else")


def test_a_track_that_is_not_in_the_library_is_refused_with_a_way_forward() -> None:
    with pytest.raises(NotFoundError) as raised:
        find_playing_track(INDEX, "Streamed Only", "Radiohead")
    assert raised.value.code == "now_not_resolvable"
    assert "play-radio" in (raised.value.hint or "")


def test_the_right_title_by_the_wrong_artist_is_refused() -> None:
    with pytest.raises(NotFoundError):
        find_playing_track(INDEX, "Creep", "Stone Temple Pilots")


def test_a_blank_artist_line_is_never_matched_on_title_alone() -> None:
    with pytest.raises(NotFoundError):
        find_playing_track(INDEX, "Creep", "")


def test_identical_rows_are_copies_and_the_first_is_used() -> None:
    twins = TrackIndex(rows(("Creep", "Radiohead"), ("Creep", "Radiohead")))
    row, copies = find_playing_track(twins, "Creep", "Radiohead")
    assert (row["item_key"], copies) == ("k0", 2)


def test_different_rows_that_both_fit_are_refused_not_guessed() -> None:
    twins = TrackIndex(rows(("Creep", "Radiohead"), ("Creep", "Radiohead, Someone")))
    with pytest.raises(AmbiguousError) as raised:
        find_playing_track(twins, "Creep", "Radiohead")
    assert raised.value.code == "ambiguous_now_playing"
    assert len(raised.value.details["candidates"]) == 2  # type: ignore[arg-type]
