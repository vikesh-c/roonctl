"""Folding titles and artists: every rule is one row in a table."""

from __future__ import annotations

import pytest

from roonctl.names import credit_position, fold_artist, fold_title, split_credits


@pytest.mark.parametrize(
    ("title", "folded"),
    [
        ("Wonderwall", "wonderwall"),
        ("WONDERWALL", "wonderwall"),
        ("Wonderwall - Remastered", "wonderwall"),
        ("Wonderwall (2014 Remaster)", "wonderwall"),
        ("Wonderwall [Remastered 2014]", "wonderwall"),
        ("Hey Jude - Remastered 2015", "hey jude"),
        ("Wish You Were Here \u2013 2011 Remaster", "wish you were here"),
        ("Let's Dance (Mono)", "lets dance"),
        ("Help! (Stereo Mix)", "help"),
        ("Song (Album Version)", "song"),
        ("Song (Single Version)", "song"),
        ("Song [Explicit]", "song"),
        ("Song - Clean", "song"),
        ("Song (Bonus Track)", "song"),
        ("(How Could You) Bring Him Home (Main Version - Explicit)", "how could you bring him home"),
        ("Song - Live - Remastered", "song live"),
    ],
)
def test_packaging_noise_is_dropped(title: str, folded: str) -> None:
    assert fold_title(title) == folded


@pytest.mark.parametrize(
    "title",
    [
        "Wonderwall (Live at Knebworth)",
        "Wonderwall - Live",
        "Wonderwall (Acoustic)",
        "Wonderwall (Demo)",
        "Wonderwall (Radio Edit)",
        "Wonderwall (Instrumental)",
    ],
)
def test_a_different_recording_stays_different(title: str) -> None:
    assert fold_title(title) != fold_title("Wonderwall")


def test_live_matches_live_only() -> None:
    assert fold_title("Wonderwall - Live") == fold_title("Wonderwall (Live)")
    assert fold_title("Wonderwall - Live (Remastered)") == fold_title("Wonderwall (Live)")


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Don\u2019t Look Back In Anger", "Don't Look Back in Anger"),
        ("Don't Look Back In Anger", "Dont Look Back In Anger"),
        ("Caf\u00e9 del Mar", "Cafe del Mar"),
        ("Girls & Boys", "Girls and Boys"),
        ("Song (feat. Someone)", "Song"),
        ("Song feat. Someone Else", "Song"),
        ("Song (ft. A, B)", "Song"),
        ("Rock\u00a0Around  the Clock", "Rock Around the Clock"),
        ("Song?!", "Song"),
        ("\u201cHeroes\u201d", "Heroes"),
    ],
)
def test_titles_that_are_the_same_song_fold_equal(left: str, right: str) -> None:
    assert fold_title(left) == fold_title(right)


def test_a_title_made_only_of_noise_is_empty() -> None:
    assert fold_title("(Remastered)") == ""


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("The Beatles", "Beatles"),
        ("the beatles", "THE BEATLES"),
        ("Beyonc\u00e9", "Beyonce"),
        ("Guns N\u2019 Roses", "Guns N' Roses"),
        ("Simon & Garfunkel", "Simon and Garfunkel"),
        ("Sigur R\u00f3s", "Sigur Ros"),
        ("Noel Gallagher\u2019s High Flying Birds", "Noel Gallagher's High Flying Birds"),
    ],
)
def test_artists_that_are_the_same_fold_equal(left: str, right: str) -> None:
    assert fold_artist(left) == fold_artist(right)


def test_other_artists_stay_other() -> None:
    assert fold_artist("The Who") != fold_artist("Who Cares")
    assert fold_artist("Oasis") != fold_artist("Oasis Chorale")
    assert fold_artist("AC/DC") == "ac dc"


@pytest.mark.parametrize(
    ("credits", "expected"),
    [
        (None, ()),
        ("", ()),
        ("Oasis", ("oasis",)),
        ("Devlin, Ed Sheeran, Bob Dylan", ("devlin", "ed sheeran", "bob dylan")),
        ("A feat. B", ("a", "b")),
        ("A ft. B", ("a", "b")),
        ("A / B", ("a", "b")),
        ("A; B", ("a", "b")),
        ("AC/DC", ("ac dc",)),
        ("The Killers, Brandon Flowers", ("killers", "brandon flowers")),
    ],
)
def test_split_credits(credits: str | None, expected: tuple[str, ...]) -> None:
    assert split_credits(credits) == expected


def test_a_name_with_commas_is_found_across_credits() -> None:
    credits = split_credits("Earth, Wind & Fire, Maurice White")
    assert credit_position(fold_artist("Earth, Wind & Fire"), credits) == 0
    assert credit_position(fold_artist("Maurice White"), credits) == 2


def test_credit_position_is_none_for_a_stranger() -> None:
    assert credit_position("oasis", split_credits("Ryan Adams, Noel Gallagher")) is None
    assert credit_position("oasis", ()) is None


def test_credit_position_reports_the_first_credit() -> None:
    assert credit_position("oasis", split_credits("Noel Gallagher, Oasis")) == 1


def test_stacked_packaging_suffixes_are_all_dropped() -> None:
    assert fold_title("Song - Remastered - Mono") == "song"
    assert fold_title("Song - Live - Remastered 2011 - Explicit") == "song live"


def test_a_hyphenated_tail_is_part_of_the_title_not_a_suffix() -> None:
    assert fold_title("Rock - n - Roll") == "rock n roll"
    assert fold_title("Hit - Me-Too") == "hit me too"


@pytest.mark.parametrize(
    "hostile",
    [
        " " * 200_000 + "x",
        " - " * 50_000,
        "(" * 50_000,
        "a" + " feat " * 30_000,
        "(" + " - Remastered" * 20_000,
        "\u00a0" * 100_000 + "-",
    ],
)
def test_hostile_input_is_folded_in_linear_time(hostile: str) -> None:
    import time

    start = time.perf_counter()
    fold_title(hostile)
    split_credits(hostile)
    assert time.perf_counter() - start < 2.0
