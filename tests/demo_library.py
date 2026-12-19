"""A small synthetic library for the discovery commands, with the traps a real one has."""

from __future__ import annotations

from .fake_core import LibraryFixture

DEMO_LIBRARY = LibraryFixture(
    tracks=(
        ("Wonderwall (Remastered)", "Oasis, Noel Gallagher"),
        ("Don't Look Back In Anger", "Oasis, Noel Gallagher"),
        ("Live Forever - Remastered 2014", "Oasis"),
        ("Champagne Supernova", "Oasis, Noel Gallagher"),
        ("Champagne Supernova (Live)", "Oasis"),
        # Covers: they credit Oasis's songwriter, not Oasis, so they must never count as Oasis.
        ("Wonderwall", "Ryan Adams, Noel Gallagher"),
        ("Supersonic", "Ryan Adams, Noel Gallagher"),
        ("Supersonic (Remastered)", "Oasis, Noel Gallagher"),
        ("Song 2", "Blur, Damon Albarn"),
        ("Girls & Boys", "Blur"),
        ("Karma Police", "Radiohead"),
        ("Creep", "Radiohead"),
        ("Bitter Sweet Symphony", "The Verve, Richard Ashcroft"),
        ("September", "Earth, Wind & Fire, Maurice White"),
        ("Boogie Wonderland", "Earth, Wind & Fire"),
        ("Yellow", "Coldplay"),
        ("Shake It Off", "Taylor Swift, Max Martin"),
    ),
    albums=(
        ("Definitely Maybe", "Oasis"),
        ("(What's the Story) Morning Glory?", "Oasis"),
        ("Parklife", "Blur"),
        ("OK Computer", "Radiohead"),
        ("The Best Of", "Earth, Wind & Fire"),
        ("Now 99", "Various Artists"),
    ),
    artists=("Oasis", "Blur", "Radiohead", "The Verve", "Earth, Wind & Fire", "Coldplay", "Ryan Adams"),
    genres=(("Pop/Rock", "6 Artists, 5 Albums"), ("R&B", "1 Artist, 1 Album"), ("Odd", "no counts here")),
    composers=40,
    playlists=2,
)
