#!/bin/sh
# Verify a release build in a clean environment. Does not publish.
set -eu

cd "$(dirname "$0")/.."

echo "== gate =="
./scripts/check.sh

echo "== build =="
rm -rf dist
uv build

echo "== clean-room install =="
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
uv venv --python 3.11 "$TMP/venv" >/dev/null
uv pip install --python "$TMP/venv/bin/python" dist/*.whl >/dev/null
"$TMP/venv/bin/roonctl" --version
"$TMP/venv/bin/roonctl" commands --json >/dev/null
"$TMP/venv/bin/roonctl" skill show >/dev/null

echo "Build verified. Tag to release (CI publishes to PyPI via Trusted Publishing):"
echo "  git tag -a vX.Y.Z -m 'roonctl X.Y.Z' && git push origin vX.Y.Z"
