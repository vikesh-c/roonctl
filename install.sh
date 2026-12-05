#!/bin/sh
# Install roonctl with uv and optionally its agent skill.
#
# POSIX sh for macOS and Linux. On Windows use `uv tool install roonctl` or
# `pipx install roonctl` instead: this script is not a PowerShell script.
#
#   curl -fsSL https://raw.githubusercontent.com/vikesh-c/roonctl/v1.0.0/install.sh | sh
#   sh install.sh --no-skill
#   sh install.sh --ref v0.1.0
#
# Environment: ROONCTL_REPO (default vikesh-c/roonctl), ROONCTL_REF (default v1.0.0).

set -eu

REPO="${ROONCTL_REPO:-vikesh-c/roonctl}"
# A release tag, not a branch: the install runs the tree's build backend, so it must
# name an immutable ref that a tag ruleset protects after publication.
REF="${ROONCTL_REF:-v1.0.0}"
INSTALL_SKILL=1

usage() {
  cat <<'EOF'
Usage: install.sh [--no-skill] [--ref REF]

  --no-skill   Install the CLI only, not the bundled agent skill.
  --ref REF    Git tag or branch to install (default: v1.0.0).
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --no-skill) INSTALL_SKILL=0; shift ;;
    --ref) REF="${2:?--ref needs a value}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ! command -v uv >/dev/null 2>&1; then
  echo "install.sh: uv is required. Install it from https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi

echo "Installing roonctl from $REPO@$REF"
uv tool install --force "git+https://github.com/$REPO.git@$REF"

if [ "$INSTALL_SKILL" -eq 1 ]; then
  if command -v roonctl >/dev/null 2>&1; then
    # Auto-detect Hermes, Claude Code, Cursor and Codex skill directories.
    roonctl skill install || echo "install.sh: skipped the agent skill; run 'roonctl skill install --target <agent>' later" >&2
  else
    echo "install.sh: roonctl is installed but not on PATH; add uv's tool bin directory to PATH, then run 'roonctl skill install'" >&2
  fi
fi

echo "Done. Try: roonctl discover"
