"""stats and radio-now through the real CLI, against a fake Core with a synthetic library."""

from __future__ import annotations

import json

import pytest

from roonctl.stats import NOT_AVAILABLE, primary_artist

from .demo_library import DEMO_LIBRARY
from .fake_core import FakeRoonCore, LibraryFixture
from .helpers import json_out, run_cli

ZONE = "Zone One"


@pytest.fixture
def library(core: FakeRoonCore) -> FakeRoonCore:
    core.library = DEMO_LIBRARY
    return core


def play(core: FakeRoonCore, title: str, artist: str) -> None:
    core.zone("zone-living")["now_playing"]["three_line"] = {"line1": title, "line2": artist, "line3": "Album"}


# -- stats ----------------------------------------------------------------------------------


def test_stats_counts_every_hierarchy(paired: dict[str, str], library: FakeRoonCore) -> None:
    code, data, err = json_out(["stats"], paired)
    assert code == 0, err
    assert data["counts"] == {"tracks": 17, "albums": 6, "artists": 7, "composers": 40, "genres": 3, "playlists": 2}


def test_stats_ranks_artists_by_tracks_and_by_albums(paired: dict[str, str], library: FakeRoonCore) -> None:
    _, data, _ = json_out(["stats", "--top", "3"], paired)
    assert data["top_artists_by_tracks"] == [
        {"artist": "Oasis", "tracks": 6},
        {"artist": "Blur", "tracks": 2},
        {"artist": "Earth, Wind & Fire", "tracks": 2},
    ]
    assert data["top_artists_by_albums"] == [
        {"artist": "Oasis", "albums": 2},
        {"artist": "Blur", "albums": 1},
        {"artist": "Earth, Wind & Fire", "albums": 1},
    ]
    assert data["top"] == 3


def test_stats_counts_a_track_toward_its_first_credit_only(paired: dict[str, str], library: FakeRoonCore) -> None:
    _, data, _ = json_out(["stats", "--top", "100"], paired)
    by_tracks = {row["artist"]: row["tracks"] for row in data["top_artists_by_tracks"]}
    assert "Noel Gallagher" not in by_tracks, "a songwriter credit is not a track by that artist"
    assert by_tracks["Ryan Adams"] == 2
    assert by_tracks["Earth, Wind & Fire"] == 2, "a name with commas is one artist"
    assert "Earth" not in by_tracks


def test_stats_parses_the_genre_breakdown_and_tolerates_odd_text(paired: dict[str, str], library: FakeRoonCore) -> None:
    _, data, _ = json_out(["stats"], paired)
    assert data["genres"] == [
        {"name": "Pop/Rock", "artists": 6, "albums": 5},
        {"name": "R&B", "artists": 1, "albums": 1},
        {"name": "Odd", "artists": None, "albums": None},
    ]


def test_stats_says_what_the_api_cannot_provide(paired: dict[str, str], library: FakeRoonCore) -> None:
    _, data, _ = json_out(["stats"], paired)
    assert data["unavailable"] == list(NOT_AVAILABLE) == ["plays", "years", "formats"]


def test_stats_is_read_only_and_uses_one_connection(paired: dict[str, str], library: FakeRoonCore) -> None:
    json_out(["stats"], paired)
    assert library.registration_attempts == 1
    assert library.executed == []
    assert not [call for call in library.calls if call[0] not in {"load", "browse"}]


def test_stats_top_defaults_to_ten_and_is_bounded(paired: dict[str, str], library: FakeRoonCore) -> None:
    _, data, _ = json_out(["stats"], paired)
    assert data["top"] == 10
    for bad in ("0", "101"):
        code, _out, _err = run_cli(["stats", "--top", bad], paired)
        assert code == 2


def test_stats_on_an_empty_library(paired: dict[str, str], core: FakeRoonCore) -> None:
    core.library = LibraryFixture(tracks=(), albums=(), artists=())
    code, data, err = json_out(["stats"], paired)
    assert code == 0, err
    assert data["counts"] == {"tracks": 0, "albums": 0, "artists": 0, "composers": 0, "genres": 0, "playlists": 0}
    assert data["top_artists_by_tracks"] == data["top_artists_by_albums"] == data["genres"] == []


def test_stats_reads_a_library_larger_than_one_page(paired: dict[str, str], core: FakeRoonCore) -> None:
    tracks = tuple((f"Song {index}", f"Artist {index % 7}") for index in range(5200))
    core.library = LibraryFixture(tracks=tracks, albums=(), artists=tuple(f"Artist {i}" for i in range(7)))
    _, data, _ = json_out(["stats", "--top", "1"], paired)
    assert data["counts"]["tracks"] == 5200
    assert data["top_artists_by_tracks"] == [{"artist": "Artist 0", "tracks": 743}]


def test_stats_human_view(paired: dict[str, str], library: FakeRoonCore) -> None:
    code, out, err = run_cli(["--human", "stats", "--top", "2"], paired)
    assert code == 0, err
    assert out.startswith("Library: 17 tracks, 6 albums, 7 artists, 40 composers, 3 genres, 2 playlists")
    assert "Most tracks:\n  Oasis: 6" in out
    assert "Not available from Roon's API: plays, years, formats" in out


@pytest.mark.parametrize(
    ("credits", "owned", "expected"),
    [
        ("Oasis, Noel Gallagher", {"oasis": "Oasis"}, "Oasis"),
        ("Earth, Wind & Fire, Maurice White", {"earth wind and fire": "Earth, Wind & Fire"}, "Earth, Wind & Fire"),
        ("Earth, Wind & Fire, Maurice White", {}, "Earth"),
        ("Unknown Artist, Someone", {"oasis": "Oasis"}, "Unknown Artist"),
        ("The Verve", {"verve": "The Verve"}, "The Verve"),
        ("", {}, None),
        (None, {}, None),
    ],
)
def test_primary_artist(credits: str | None, owned: dict[str, str], expected: str | None) -> None:
    assert primary_artist(credits, owned) == expected


# -- radio-now -----------------------------------------------------------------------------------


def test_radio_now_dry_run_resolves_the_exact_library_track_and_sends_nothing(
    paired: dict[str, str], library: FakeRoonCore
) -> None:
    play(library, "Live Forever (2014 Remaster)", "Oasis")
    code, data, err = json_out(["--dry-run", "--zone", ZONE, "radio-now"], paired)
    assert code == 0, err
    assert data["resolved_by"] == "library"
    assert data["seed"] == {
        "title": "Live Forever (2014 Remaster)",
        "artist": "Oasis",
        "library": {"title": "Live Forever - Remastered 2014", "subtitle": "Oasis"},
    }
    assert (data["action"], data["executed"], data["dry_run"], data["replaces_queue"]) == (
        "Start Radio",
        False,
        True,
        True,
    )
    assert library.executed == []


def test_radio_now_starts_radio_from_that_track_and_verifies_the_zone(
    paired: dict[str, str], library: FakeRoonCore
) -> None:
    play(library, "Karma Police", "Radiohead")
    code, data, err = json_out(["--zone", ZONE, "radio-now"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert library.executed == ["Start Radio"]
    assert library.zone("zone-living")["state"] == "playing"


def test_radio_now_never_uses_the_core_wide_search(paired: dict[str, str], library: FakeRoonCore) -> None:
    play(library, "Creep", "Radiohead")
    json_out(["--zone", ZONE, "radio-now"], paired)
    assert not [call for call in library.calls if call[0] == "search"]


def test_radio_now_accepts_a_multi_artist_now_playing_line(paired: dict[str, str], library: FakeRoonCore) -> None:
    play(library, "Song 2", "Blur / Damon Albarn")
    code, data, err = json_out(["--dry-run", "--zone", ZONE, "radio-now"], paired)
    assert code == 0, err
    assert data["seed"]["library"]["title"] == "Song 2"


def test_radio_now_refuses_a_track_that_is_not_in_the_library(paired: dict[str, str], library: FakeRoonCore) -> None:
    play(library, "Streamed Only", "Radiohead")
    code, out, err = run_cli(["--zone", ZONE, "radio-now"], paired)
    assert (code, out) == (5, "")
    error = json.loads(err)["error"]
    assert error["code"] == "now_not_resolvable"
    assert "play-radio" in error["hint"]
    assert library.executed == []


def test_radio_now_refuses_instead_of_guessing_between_different_library_tracks(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    core.library = LibraryFixture(
        tracks=(("Creep", "Radiohead"), ("Creep", "Radiohead, Someone")), albums=(), artists=()
    )
    play(core, "Creep", "Radiohead")
    code, _out, err = run_cli(["--zone", ZONE, "radio-now"], paired)
    assert code == 6
    assert json.loads(err)["error"]["code"] == "ambiguous_now_playing"
    assert core.executed == []


def test_radio_now_treats_identical_library_rows_as_copies(paired: dict[str, str], core: FakeRoonCore) -> None:
    core.library = LibraryFixture(tracks=(("Creep", "Radiohead"), ("Creep", "Radiohead")), albums=(), artists=())
    play(core, "Creep", "Radiohead")
    code, data, err = json_out(["--dry-run", "--zone", ZONE, "radio-now"], paired)
    assert code == 0, err
    assert data["copies"] == 2


def test_radio_now_with_nothing_playing(paired: dict[str, str], library: FakeRoonCore) -> None:
    code, _out, err = run_cli(["--zone", "Office", "radio-now"], paired)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "nothing_playing"


def test_radio_now_human_view(paired: dict[str, str], library: FakeRoonCore) -> None:
    play(library, "Creep", "Radiohead")
    code, out, err = run_cli(["--human", "--dry-run", "--zone", ZONE, "radio-now"], paired)
    assert code == 0, err
    assert out.strip() == "Would start Roon Radio from Creep by Radiohead (the queue is replaced)."
