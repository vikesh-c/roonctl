#!/bin/sh
# Print one release's CHANGELOG section, for use as the GitHub release notes.
#
#   scripts/changelog-section.sh v1.0.1 [CHANGELOG.md]
#
# Prints the body under "## [1.0.1]" up to the next "## [" heading, without the
# version heading itself and without a "### Notes" section, which records the
# gate for maintainers rather than changes for users. Trailing blank lines are
# trimmed. Exits 1 when the section is missing, so a tag cannot ship without
# notes.
set -eu

tag="${1:?usage: changelog-section.sh TAG [CHANGELOG.md]}"
file="${2:-CHANGELOG.md}"
version="${tag#v}"

if [ ! -f "$file" ]; then
  echo "changelog-section.sh: $file not found" >&2
  exit 1
fi

notes="$(
  awk -v heading="## [$version]" '
    index($0, heading) == 1 { inside = 1; next }
    !inside { next }
    index($0, "## [") == 1 { exit }
    /^### Notes$/ { skipping = 1; next }
    skipping && /^### / { skipping = 0 }
    skipping { next }
    { body[++n] = $0 }
    END {
      while (n > 0 && body[n] ~ /^[[:space:]]*$/) n--
      for (i = 1; i <= n; i++) print body[i]
    }
  ' "$file"
)"

if [ -z "$notes" ]; then
  echo "changelog-section.sh: $file has no '$version' section" >&2
  exit 1
fi

printf '%s\n' "$notes"
