# Driving roonctl from an agent

This page is the short contract. The bundled skill (`roonctl skill show`) is the same
information packaged for Hermes, Claude Code, Cursor, Codex and every other supported
agent as a short quick start; `roonctl skill show --reference` prints the full manual,
and `roonctl skill targets` lists where both files install.

## Discover the surface

```console
roonctl commands --json
roonctl schema zone_list
roonctl schema error
roonctl schema --command play
```

`commands --json` returns every leaf command with `summary`, `changes_state`, `dry_run`,
`output` (the schema name) and `examples`. It also returns the exit-code table.
`schema <name>` returns a JSON Schema for that output. Schemas are permissive by design:
a new Roon field does not break a consumer. `schema error` publishes the error object
(`code`, `message`, `exit_code`, `hint`, `details`); the gate validates real error
output against it.

## Output and errors

- JSON on stdout when stdout is not a TTY, or with `--json`. One document per command.
- `--compact` prints that document on one line; `--terse` drops null and empty fields
  from it (keys an agent acts on - `item_key`, `zone_id`, `three_line`, `hint`,
  `error.code` - are never empty). Add either to any command.
- `--human` forces the table view; never parse it.
- Errors are one JSON object on stderr:

  ```json
  {"error": {"code": "ambiguous_zone", "message": "2 zones match 'Zone'", "exit_code": 6,
             "hint": "spell the full zone name, or pass an id",
             "details": {"candidates": [{"zone_id": "z1", "display_name": "Zone One"},
                                        {"zone_id": "z2", "display_name": "Zone One Upstairs"}]}}}
  ```

- Read `exit_code` when you need a decision: 5 is "nothing matched", 6 is "ambiguous,
  retry with a full name or id", 4 is "pair first", 3 is "unreachable".

## Safe mutation

Every state-changing command accepts `--dry-run`:

```console
$ roonctl --dry-run play --zone "Zone One" Library Albums "Album Title"
{"dry_run": true, "action": "Play Now", "item": "Album Title", ...}
```

For an item identified by `--item-key`, `browse` requires the item's own `--item-hint`
and never selects an action: `list` and `action_list` navigate, and `--item-hint action`
is refused. To run an action on a leaf, use `play`, `play-radio` or `action`, each of
which accepts `--item-key` and reports what it would do under `--dry-run`.

Pattern:

1. Read state (`zones`, `now`, `queue`) and keep what you will restore.
2. Plan with `--dry-run`.
3. Execute without `--dry-run`.
4. Re-read and verify.
5. Restore what you changed. A replaced queue cannot be restored.

## Recipes

Now playing for the default zone:

```console
roonctl now --json | jq -r '.now_playing.three_line.line1'
```

Pause only if playing:

```console
state=$(roonctl zones --json | jq -r '.[] | select(.display_name=="Zone One") | .state')
[ "$state" = "playing" ] && roonctl pause --zone "Zone One"
```

Play the top search result:

```console
roonctl play --zone "Zone One" --search "album title"
roonctl play --zone "Zone One" --search "album title" --type album
```

When the album, playlist, artist or track is already known by name, use a browse path
instead of `--search`: `play`, `action` and `play-all` resolve it through the whole
level and skip the search round trip. Keep `--search` for discovery when the spelling
is uncertain.

`--search` resolves the best hit (or the chosen `--type` group), drills into its
action list and runs the action in one connection. `play` prefers an album or artist's
Play action over a track row; `play-radio` looks for `Start Radio`; `action` looks for
the exact action title you pass. Use `--dry-run` to see the chosen `item`, `action` and
`search_path` before anything plays.

**Queue warning:** Play Now (and Play Album / Play Artist) replaces the zone's queue,
and `transfer` replaces the destination queue. Roon has no queue restore. Use
`action --action Queue` or `Add Next` to add without replacing.

Jump to a row in the current queue:

```console
roonctl queue --zone "Zone One" --json      # read the queue_item_id values
roonctl play-from-here --position 3 --zone "Zone One"
roonctl play-from-here 591846 --zone "Zone One"
```

`--position` is 1-based and resolves to that row's `queue_item_id` in the same
connection. Do not pass a position as the id: Roon ignores an id that is not in the
queue and sends no reply, so roonctl checks first and exits 5 with the valid ids.
After sending, it verifies the now-playing item and exits 9 (`action_not_verified`)
if the zone did not move.

Stream events for a minute:

```console
roonctl watch --zone "Zone One" --queue --duration 60 --json
```

Each line is an object with `event` (`snapshot`, `zone`, `seek`, `zone_removed`,
`queue`, `heartbeat`, `end`), a UTC `ts`, and the event body. `end.reason` is one of
`duration`, `max_events`, `signal`, `unsubscribed`, `connection_lost`. Roon allows
one live registration per extension id, so any other `roonctl` command replaces a
live `watch`; when that happens `watch` emits `connection_lost` and exits 3 instead
of heartbeating a dead stream.

A silent Core reaches exit 3 in about 19 s at the defaults, and about 12 s with
`--no-reconnect`. An agent that needs a fast failure passes `--keepalive 1
--ping-timeout 1`, which brings the same exit to about 5 s (3 s with `--no-reconnect`).

Set a volume in native increments:

```console
roonctl volume --zone "Zone One" --step +1
```

`--by` takes percent, `--step` takes native steps, `--raw` takes native units, and
`--set` takes percent. The reply includes `before_percent`, `target_percent` and the
native `value`.

## Pairing once

An agent cannot tap Enable in Roon. The one human step:

```console
roonctl config core add main --host <core>
roonctl pair
```

Then the human opens **Roon → Settings → Extensions → roonctl → Enable**. `pair` prints
a waiting event on stderr and the paired payload on stdout. After that, every command
runs unattended.

## Config the agent should not edit

Do not write tokens by hand or paste them into prompts. The CLI manages
`tokens.json` (mode 0600). If a Core is replaced, remove its token with
`roonctl config core remove <name>` and pair again.
