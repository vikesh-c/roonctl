"""Call the real CLI entry point in-process and capture JSON, stdout and exit code."""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest.mock import patch

from roonctl.cli import run


def run_cli(args: list[str], env: dict[str, str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    saved = os.environ.copy()
    os.environ.update(env)
    try:
        with (
            patch.object(sys, "argv", ["roonctl", *args]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            try:
                run()
                code = 0
            except SystemExit as exc:
                code = int(exc.code or 0)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return code, stdout.getvalue(), stderr.getvalue()


def json_out(args: list[str], env: dict[str, str]) -> tuple[int, Any, str]:
    code, out, err = run_cli(args, env)
    data: Any = None
    if out.strip():
        data = json.loads(out)
    return code, data, err
