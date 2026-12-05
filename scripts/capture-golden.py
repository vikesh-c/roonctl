"""Capture the golden output of every command against the fake Core.

Run from the repository root with the gate's interpreter:

    .venv/bin/python scripts/capture-golden.py

Commit ``tests/golden/commands.json``. ``tests/test_command_golden.py`` replays every
case and fails on any byte difference outside the normalised volatile fields, so a
refactor of the JSON boundary cannot silently change what a caller sees.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.golden import capture, golden_path


def main() -> int:
    captured = capture()
    target = golden_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(captured, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {target} ({len(captured)} commands)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
