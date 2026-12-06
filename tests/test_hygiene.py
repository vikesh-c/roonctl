"""Repository hygiene that a diff cannot show: text files end with one newline.

Every tool that concatenates or diffs text assumes a final newline (``cat``, ``git``,
``patch``); a missing one shows up as ``\\ No newline at end of file`` and, once, as a
golden-file difference nobody asked for. This walks the tracked tree, skips binaries,
and fails on a missing or doubled final newline.
"""

from __future__ import annotations

import ast
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from roonctl.files import atomic_write

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", ".ruff_cache", ".mypy_cache", ".pytest_cache", "dist", "build", "htmlcov"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2", ".gz", ".zip", ".pyc"}


def _tracked_files() -> list[Path]:
    git = shutil.which("git")
    assert git is not None, "git is required for the hygiene walk"
    result = subprocess.run(  # noqa: S603 - git comes from shutil.which, argv is fixed
        [git, "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return [ROOT / name for name in result.stdout.decode().split("\0") if name]


def test_every_tracked_text_file_ends_with_exactly_one_newline() -> None:
    offenders: list[str] = []
    checked = 0
    for path in _tracked_files():
        if not path.is_file() or path.suffix in BINARY_SUFFIXES or SKIP_DIRS & set(path.parts):
            continue
        data = path.read_bytes()
        if not data or b"\0" in data[:4096]:  # empty files and binaries are fine
            continue
        checked += 1
        name = path.relative_to(ROOT).as_posix()
        if not data.endswith(b"\n"):
            offenders.append(f"{name}: no final newline")
        elif data.endswith(b"\n\n"):
            offenders.append(f"{name}: blank line at end of file")
    assert checked > 50, f"only {checked} files inspected; the walker is not seeing the tree"
    assert not offenders, "fix with `printf '\\n' >> FILE` or remove the blank line:\n" + "\n".join(offenders)


def test_the_atomic_writer_still_asks_for_durability() -> None:
    """The suite patches os.fsync away for speed; prove the writer still calls it."""
    calls: list[int] = []
    target = Path(tempfile.mkdtemp()) / "probe.toml"
    with mock.patch.object(os, "fsync", calls.append):
        atomic_write(target, b"value = 1\n")
    assert len(calls) == 1, f"os.fsync called {len(calls)} times"
    assert target.read_bytes() == b"value = 1\n"
    if os.name != "nt":  # Windows does not report POSIX permission bits
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_no_test_sleeps_for_a_fixed_interval() -> None:
    """Waiting for an event beats sleeping past it: sleeps are the suite's hidden cost.

    A test may hop threads with a short ``time.sleep`` (under half a second), but a
    long fixed sleep is either a race in disguise or a wall-clock tax on every run.
    """
    offenders: list[str] = []
    for path in sorted((ROOT / "tests").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            function = node.func
            if not (
                isinstance(function, ast.Attribute)
                and function.attr == "sleep"
                and isinstance(function.value, ast.Name)
                and function.value.id == "time"
            ):
                continue
            argument = node.args[0]
            if isinstance(argument, ast.Constant) and isinstance(argument.value, int | float) and argument.value >= 0.5:
                offenders.append(f"{path.name}:{node.lineno} sleeps {argument.value}s")
    assert not offenders, "; ".join(offenders)
