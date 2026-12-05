#!/bin/sh
# Save the current state of a zone, change it, then restore it.
# Usage: snapshot-restore.sh "Zone One"
set -eu
zone="${1:?usage: snapshot-restore.sh ZONE}"

before="$(roonctl now --zone "$zone" --json)"
state="$(printf '%s' "$before" | jq -r '.state')"
position="$(printf '%s' "$before" | jq -r '.now_playing.seek_position // 0')"

restore() {
  case "$state" in
    playing) roonctl seek --zone "$zone" --to "$position" >/dev/null 2>&1 || true
             roonctl playpause --zone "$zone" >/dev/null 2>&1 || true ;;
    paused)  roonctl pause --zone "$zone" >/dev/null 2>&1 || true ;;
    *)       roonctl stop --zone "$zone" >/dev/null 2>&1 || true ;;
  esac
}
trap restore EXIT INT TERM

# Your change goes here, for example:
# roonctl volume --zone "$zone" --by -5
