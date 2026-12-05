#!/bin/sh
# What is playing, as one line, suitable for a status bar or a cron job.
set -eu
roonctl now --json | jq -r '
  if .now_playing.three_line.line1 then
    "\(.display_name): \(.state) — \(.now_playing.three_line.line1) — \(.now_playing.three_line.line2 // "")"
  else
    "\(.display_name): \(.state)"
  end'
