"""Finding the playing track among library rows, on the synthetic library."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from roonctl.browsing import SCAN_MAX_ITEMS, Level
from roonctl.catalog import TrackIndex, find_playing_track, incomplete_warning, is_incomplete
from roonctl.errors import AmbiguousError, NotFoundError
from roonctl.models import BrowseItem, BrowseList
from roonctl.names import split_credits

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


def test_an_artist_credited_only_as_a_writer_is_not_the_performer() -> None:
    index = TrackIndex(rows(("Hurt", "Nine Inch Nails, Trent Reznor")))
    with pytest.raises(NotFoundError):
        find_playing_track(index, "Hurt", "Trent Reznor")
    row, _ = find_playing_track(index, "Hurt", "Nine Inch Nails / Trent Reznor")
    assert row["item_key"] == "k0"


def test_a_with_subtitle_is_a_different_song_and_never_a_copy() -> None:
    index = TrackIndex(rows(("Forever (With You)", "Band"), ("Forever", "Band")))
    row, copies = find_playing_track(index, "Forever", "Band")
    assert (row["item_key"], copies) == ("k1", 1)
    row, copies = find_playing_track(index, "Forever (With You)", "Band")
    assert (row["item_key"], copies) == ("k0", 1)


def test_an_identical_title_wins_over_one_that_only_folds_equal() -> None:
    index = TrackIndex(rows(("Song (Clean)", "Band"), ("Song", "Band")))
    row, copies = find_playing_track(index, "SONG", "Band")
    assert (row["item_key"], copies) == ("k1", 1)


def test_titles_that_only_fold_equal_are_refused_when_none_reads_identically() -> None:
    index = TrackIndex(rows(("Song (Clean)", "Band"), ("Song [Explicit]", "Band")))
    with pytest.raises(AmbiguousError) as raised:
        find_playing_track(index, "Song", "Band")
    assert len(raised.value.details["candidates"]) == 2  # type: ignore[arg-type]


def test_rows_with_different_titles_are_not_copies_of_each_other() -> None:
    index = TrackIndex(rows(("Hey Jude (Mono)", "Band"), ("Hey Jude (Stereo)", "Band")))
    with pytest.raises(AmbiguousError):
        find_playing_track(index, "Hey Jude", "Band")


def test_a_blank_artist_line_says_so_instead_of_blaming_a_stream_title() -> None:
    with pytest.raises(NotFoundError) as raised:
        find_playing_track(INDEX, "Creep", "  ")
    assert "no artist line" in raised.value.message


def test_a_cut_short_scan_says_the_library_was_not_fully_read() -> None:
    with pytest.raises(NotFoundError) as raised:
        find_playing_track(INDEX, "Streamed Only", "Radiohead", complete=False)
    assert "larger" in raised.value.message


def test_a_level_cut_short_by_the_scan_cap_warns() -> None:
    cut = Level(items=[{"title": "a"}], listing=BrowseList(count=3))
    assert is_incomplete(cut)
    assert incomplete_warning(cut, "tracks") == [
        f"read only 1 of 3 tracks; roonctl scans at most {SCAN_MAX_ITEMS} rows"
    ]
    whole = Level(items=[{"title": "a"}], listing=BrowseList(count=1))
    assert not is_incomplete(whole)
    assert incomplete_warning(Level(items=[]), "tracks") == []


def test_different_rows_that_both_fit_are_refused_not_guessed() -> None:
    twins = TrackIndex(rows(("Creep", "Radiohead"), ("Creep", "Radiohead, Someone")))
    with pytest.raises(AmbiguousError) as raised:
        find_playing_track(twins, "Creep", "Radiohead")
    assert raised.value.code == "ambiguous_now_playing"
    assert len(raised.value.details["candidates"]) == 2  # type: ignore[arg-type]


def test_credits_are_folded_only_for_rows_that_share_the_playing_title() -> None:
    library = rows(*[(f"Song {n}", f"Artist {n}, Writer {n}") for n in range(50)], ("Song 7", "Someone Else"))
    with patch("roonctl.catalog.split_credits", wraps=split_credits) as spy:
        index = TrackIndex(library)
        assert spy.call_count == 0
        row, copies = find_playing_track(index, "Song 7", "Artist 7")
    assert (row["subtitle"], copies) == ("Artist 7, Writer 7", 1)
    assert spy.call_count == 3, "the two rows titled Song 7 and the playing artist line, nothing else"
