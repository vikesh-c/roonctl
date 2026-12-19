"""Fold track titles and artist names so the same thing written two ways compares equal.

Roon spells one song differently from place to place: a now-playing line says
``Wonderwall (2014 Remaster)``, the library row ``Wonderwall - Remastered``; one credits
``Beyoncé``, the other ``Beyonce``. These are pure functions with no I/O, so every rule
is a table-driven test.

Titles keep what makes a recording *different*: ``(Live at Knebworth)``, ``(Acoustic)``,
``(With You)`` and ``(Demo)`` survive folding, so a live version only matches a live
version. Only packaging noise is dropped: remaster notes, mono/stereo labels,
``Album Version``, ``Explicit`` and featured-artist credits.
"""

from __future__ import annotations

import re
import unicodedata

from .resolve import fold_name

# Every pattern below runs on text whose whitespace was squashed to single spaces first
# (see ``_squash``), so none needs ``\s+``: a run of spaces cannot make a match quadratic.
# Folded text inside brackets, or after " - ", that only describes the packaging.
_NOISE = re.compile(
    r"""^(?:
        (?:\d{4}\ )?(?:digital(?:ly)?\ )?remaster(?:ed)?(?:\ (?:version|edition|\d{4}))*
        |(?:\d{4}\ )?(?:mono|stereo)(?:\ (?:version|mix|remaster(?:ed)?))?
        |(?:album|single|main|original\ album|lp)\ version
        |explicit(?:\ version)?
        |clean(?:\ version)?
        |bonus\ track
        |(?:feat|ft|featuring)\b.*
    )$""",
    re.VERBOSE,
)
_BRACKETED = re.compile(r" ?[(\[]([^()\[\]]*)[)\]]")
_FEATURED_TAIL = re.compile(r" (?:feat|ft|featuring)\.? .+$")
_NOT_WORD = re.compile(r"[^\w]+")
_JOINERS = re.compile(r" / | ?; ?| (?:feat\.?|ft\.?|featuring) ", re.IGNORECASE)
_NOISE_PARTS = re.compile(r" - |, ?")


def _strip_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _squash(text: str) -> str:
    """Every run of whitespace (non-breaking spaces included) as one space."""
    return " ".join(text.split())


def _plain(text: str) -> str:
    """Case, typography and accents folded; ``&`` read as ``and``; punctuation gone."""
    folded = _strip_marks(fold_name(text)).replace("&", " and ")
    without_apostrophes = folded.replace("'", "").replace("\u02bc", "")
    return " ".join(_NOT_WORD.sub(" ", without_apostrophes).split())


def _is_noise(text: str) -> bool:
    """True when every part of a bracket or suffix only describes the packaging."""
    folded = _squash(fold_name(text))
    if _NOISE.match(folded):
        return True
    parts = [part for part in _NOISE_PARTS.split(folded) if part]
    return len(parts) > 1 and all(_NOISE.match(part) for part in parts)


def _drop_noise_groups(text: str) -> str:
    def keep(match: re.Match[str]) -> str:
        return "" if _is_noise(match.group(1)) else match.group(0)

    return _BRACKETED.sub(keep, text)


def _drop_noise_suffixes(text: str) -> str:
    """Remove trailing `` - Remastered``-style suffixes, however many are stacked."""
    while True:
        head, dash, tail = text.rpartition(" - ")
        if not dash or "-" in tail or not _is_noise(tail):
            return text
        text = head


def plain_title(title: str) -> str:
    """The title as written, only case and runs of whitespace folded; nothing is dropped.

    >>> plain_title("Forever  (With You)")
    'forever (with you)'
    """
    return _squash(fold_name(title))


def fold_title(title: str) -> str:
    """The comparison key for a track title.

    >>> fold_title("Wonderwall - Remastered")
    'wonderwall'
    >>> fold_title("Wonderwall (Live at Knebworth)")
    'wonderwall live at knebworth'
    """
    text = _drop_noise_suffixes(_drop_noise_groups(plain_title(title)))
    return _plain(_FEATURED_TAIL.sub("", text))


def fold_artist(name: str) -> str:
    """The comparison key for an artist name; a leading ``The`` does not count.

    >>> fold_artist("The Beatles") == fold_artist("beatles")
    True
    """
    folded = _plain(name)
    return folded[4:] if folded.startswith("the ") else folded


def split_credits(credits: str | None) -> tuple[str, ...]:
    """The folded credits of a track row, in the order Roon lists them.

    Roon prints a track's credits as one comma-separated subtitle, performers first
    (``Devlin, Ed Sheeran, Bob Dylan``). Featured-artist joiners inside a credit
    (``A feat. B``, ``A / B``) become separate credits.
    """
    if not credits:
        return ()
    parts: list[str] = []
    for chunk in _squash(credits).split(","):
        parts.extend(piece for piece in _JOINERS.split(chunk) if piece.strip())
    return tuple(folded for folded in (fold_artist(part) for part in parts) if folded)
