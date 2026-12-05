#!/bin/sh
# Run the full local gate on every supported Python from the committed lockfile,
# two workers to mimic a two-core CI runner.
set -eu

cd "$(dirname "$0")/.."

for version in 3.11 3.12 3.13; do
  venv=".venv-$version"
  echo "== Python $version =="
  # `uv sync --locked` installs exactly the locked set, as CI does, and proves the
  # lock resolves on this interpreter; `--extra dev` adds the gate tools.
  UV_PROJECT_ENVIRONMENT="$venv" uv sync --locked --extra dev --python "$version" >/dev/null
  # The leg is synced from the lock above; tell the nested gate to use it rather
  # than re-syncing the default .venv on this interpreter.
  ROONCTL_SKIP_UV_SYNC=1 PYTHON="$venv/bin/python" RUFF="$venv/bin/ruff" \
    PYTEST_WORKERS="${PYTEST_WORKERS:-2}" ./scripts/check.sh
done
