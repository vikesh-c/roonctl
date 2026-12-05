#!/bin/sh
# The local gate. Run from the repository root before every commit.
set -eu

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  if [ -x .venv/bin/python ]; then
    PYTHON=.venv/bin/python
  elif [ -x .venv/Scripts/python.exe ]; then
    # Windows venvs keep executables in Scripts; Git Bash can run them by path.
    PYTHON=.venv/Scripts/python.exe
  else
    PYTHON=.venv/bin/python
  fi
fi
RUFF="${RUFF:-}"
if [ -z "$RUFF" ]; then
  if [ -x .venv/bin/ruff ]; then
    RUFF=.venv/bin/ruff
  elif [ -x .venv/Scripts/ruff.exe ]; then
    RUFF=.venv/Scripts/ruff.exe
  else
    RUFF=.venv/bin/ruff
  fi
fi
# CONTRIBUTING.md quotes this number; test_docs_drift.py keeps the two in step.
# CI sets SUITE_BUDGET_SECONDS per runner: Windows is much slower than Linux.
SUITE_BUDGET_SECONDS=45
if [ -n "${SUITE_BUDGET_SECONDS_OVERRIDE:-}" ]; then
  SUITE_BUDGET_SECONDS="$SUITE_BUDGET_SECONDS_OVERRIDE"
fi
# "auto" on a laptop; set PYTEST_WORKERS=2 to simulate a two-core CI runner.
PYTEST_WORKERS="${PYTEST_WORKERS:-auto}"

echo "== uv sync --locked --extra dev =="
if [ "${ROONCTL_SKIP_UV_SYNC:-0}" = "1" ]; then
  # check-matrix.sh already synced this leg's environment with the lock; a second
  # sync would touch the default .venv and prove nothing about this interpreter.
  echo "check.sh: using the caller's locked environment (ROONCTL_SKIP_UV_SYNC=1)"
else
  if ! command -v uv >/dev/null 2>&1; then
    echo "check.sh: uv is required (https://docs.astral.sh/uv/)" >&2
    exit 1
  fi
  uv sync --locked --extra dev
fi

if [ ! -f "$PYTHON" ]; then
  echo "check.sh: $PYTHON not found after uv sync" >&2
  exit 1
fi
if [ ! -f "$RUFF" ]; then
  echo "check.sh: $RUFF not found after uv sync" >&2
  exit 1
fi

echo "== ruff check =="
"$RUFF" check src tests

echo "== ruff format --check =="
"$RUFF" format --check src tests

echo "== mypy =="
"$PYTHON" -m mypy

echo "== generated docs =="
"$PYTHON" scripts/gen-command-docs.py --check

# The coverage floor lives in pyproject.toml; never repeat it here.
COVERAGE_FLOOR="$("$PYTHON" -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["tool"]["coverage"]["report"]["fail_under"])')"

echo "== pytest (branch coverage, min ${COVERAGE_FLOOR}%) =="
SUITE_STARTED=$(date +%s)
"$PYTHON" -m pytest -q -n "$PYTEST_WORKERS" --cov=roonctl --cov-branch --cov-report=term-missing --cov-fail-under="$COVERAGE_FLOOR"
SUITE_ELAPSED=$(( $(date +%s) - SUITE_STARTED ))
if [ "$SUITE_ELAPSED" -gt "$SUITE_BUDGET_SECONDS" ]; then
  echo "check.sh: suite took ${SUITE_ELAPSED}s, over the ${SUITE_BUDGET_SECONDS}s budget in CONTRIBUTING.md" >&2
  exit 1
fi

echo "All checks passed."
