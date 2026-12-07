#!/bin/sh
# Install roonctl with uv and optionally its agent skill.
#
# POSIX sh for macOS and Linux. On Windows use `uv tool install roonctl` or
# `pipx install roonctl` instead: this script is not a PowerShell script.
#
#   curl -fsSL https://raw.githubusercontent.com/vikesh-c/roonctl/main/install.sh | sh
#   sh install.sh --no-skill
#   sh install.sh --ref v1.0.4
#
# Environment: ROONCTL_REF (pin a tag or branch; default: the latest PyPI release),
# ROONCTL_REPO (the repository used with ROONCTL_REF; default vikesh-c/roonctl).

set -eu

REPO="${ROONCTL_REPO:-vikesh-c/roonctl}"
REF="${ROONCTL_REF:-}"
INSTALL_SKILL=1

usage() {
  cat <<'EOF'
Usage: install.sh [--no-skill] [--ref REF]

  --no-skill   Install the CLI only, not the bundled agent skill.
  --ref REF    Install a git tag or branch instead of the latest PyPI release.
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

if [ -n "$REF" ]; then
  echo "Installing roonctl from $REPO@$REF"
  uv tool install --force "git+https://github.com/$REPO.git@$REF"
else
  echo "Installing the latest roonctl release from PyPI"
  uv tool install --force roonctl
fi

if [ "$INSTALL_SKILL" -eq 1 ]; then
  if command -v roonctl >/dev/null 2>&1; then
    # Auto-detect Hermes, Claude Code, Cursor and Codex skill directories.
    roonctl skill install || echo "install.sh: skipped the agent skill; run 'roonctl skill install --target <agent>' later" >&2
  else
    echo "install.sh: roonctl is installed but not on PATH; add uv's tool bin directory to PATH, then run 'roonctl skill install'" >&2
  fi
fi

echo "Done. Try: roonctl discover"
