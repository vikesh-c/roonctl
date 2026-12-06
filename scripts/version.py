"""Print the single declared project version.

The version lives in ``src/roonctl/__init__.py`` and hatchling reads it from there,
so PyPI metadata and ``roonctl --version`` cannot disagree. The release workflow uses
this script to check that a tag matches before it builds anything.
"""

from __future__ import annotations

import re
from pathlib import Path

VERSION_FILE = Path("src/roonctl/__init__.py")
VERSION_LINE = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)


def main() -> None:
    text = VERSION_FILE.read_text(encoding="utf-8")
    match = VERSION_LINE.search(text)
    if match is None:
        raise SystemExit(f"no __version__ line in {VERSION_FILE}")
    print(match.group(1))


if __name__ == "__main__":
    main()
