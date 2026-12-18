---
name: roonctl
description: Use when controlling Roon (zones, playback, volume, browsing, queue, live events) from the command line or an agent.
version: 1.1.0
---

# roonctl

Control a Roon Core from the shell. Output is JSON unless stdout is a TTY (`--json`
forces it); `--compact` prints one line, `--terse` drops null and empty fields,
`--dry-run` previews changes. Errors print `{"error": {...}}` on stderr and exit
non-zero.

<!-- roonctl-skill-version: 1.1.0 -->

## Setup

```bash
roonctl discover            # LAN, Tailscale, local /24s
roonctl pair                # then tap Enable in Roon > Settings > Extensions
roonctl status --json       # authorized: true, zones: N
```

Several Cores exit 6 with candidates: `roonctl config core add NAME --host HOST`.

## Orient

```bash
roonctl commands --json     # every command and param, exit codes
roonctl zones --json        # zone ids, states, now playing, volume_percent
```

Names resolve when exactly one object matches; otherwise the command exits 6
(`ambiguous`) with candidates and ids. Prefer ids when scripting.

## Browse path first; search for discovery

When the album, playlist, artist or track is known by name, use a browse path, not
search: `browse`, `play`, `action` and `play-all` resolve it through the whole level.

```bash
roonctl browse Library Albums --match "Album Name" --json
roonctl play --zone Office Library Albums "Album Name"
```

Keep `search` for an unknown spelling or a track you cannot place: about 0.5 s on the
Core, shared by every client, and a mismatch is refused with `search_results_unrelated`.

Filters (`--match`, `--match-title`, `--match-subtitle`, `--exclude*`, `--regex`) narrow
any list; one that matches nothing shows in `warnings`, and nested fields use dotted
paths (`input_prompt.prompt`). Duplicate titles exit 6: add `--match-subtitle TEXT`, or
`--match-title TEXT --index N`. `browse` refuses items whose `hint` is `action`.

## Play and control

```bash
roonctl play --zone Office Library Albums "Album Name"
roonctl play-radio --zone Office --search "artist name"
roonctl volume --zone Office --set 40
roonctl transfer --from Office --to "Zone Two"
```

`play-all` reads the whole level, applies the same filters, optionally shuffles locally,
plays the first match and queues the rest; `--dry-run` previews the plan.

**Queue warning:** `play` with Play Now (and Play Album / Play Artist) and `transfer`
replace the queue; Roon cannot restore it. Use `action --action Queue` or `Add Next` to
add without replacing.

An `item_key` is scoped to the live browse stack: never carry one between processes.
Resolve and act in one connection with `--search` or a browse path.

## Discover

```bash
roonctl stats --json                                    # counts, top artists
roonctl radio-now --zone Office --dry-run               # radio from the playing library track
```

`radio-now` replaces the queue and refuses rather than guess when the track is not in
the library. Roon's API has no plays or years.

## Watch

`roonctl watch --zone Office --json` streams NDJSON events ending in `end`. One live
registration per extension id: another roonctl command replaces a running watch.

## Exit codes

`0` ok · `2` usage · `3` connect · `4` auth · `5` not found · `6` ambiguous ·
`7` unsupported · `8` timeout · `9` refused · `10` protocol.

Read `error.code` and `error.hint`; both are stable. Common fixes: `zone_required`
(`--zone` or a profile), `auth_required` (`roonctl pair`), `zone_not_found`
(`roonctl zones`).

## Safety

An agent never starts audible playback without the user's explicit request. Preview a
play or a control change with `--dry-run` and wait for the go-ahead before sending it.

Only touch zones the user names. Before an audible test, record zone state, volume and
queue position; restore them afterwards. Do not run `group`, `ungroup`, `transfer` or
`standby` without explicit approval: they change what other people hear.

## Reference

`roonctl skill show --reference` (installed skills: `reference.md` beside `SKILL.md`).
