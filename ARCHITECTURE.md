# Architecture

roonctl is a one-shot CLI over Roon's Extension API. It has no daemon, no database and
no background sync. This document explains the pieces and the decisions behind them.

## Layers

```
┌─────────────────────────────────────────────────────────────┐
│ cli/            click commands, JSON/human output, exit codes│
├─────────────────────────────────────────────────────────────┤
│ spec.py         command metadata, exit-code table            │
│ schemas.py      JSON Schema for every output shape           │
│ render.py       human tables and lines                       │
├─────────────────────────────────────────────────────────────┤
│ resolve.py      name -> one zone/output/item, or ambiguity   │
│ volume.py       percent <-> native volume scales             │
│ browsing.py     browse stack, item search, play actions      │
│ playall.py      plan a multi-item play, then execute it      │
│ filters.py      repeatable --match/--exclude predicates      │
│ verify.py       read the zone back and prove the effect      │
│ names.py        fold titles and artists so spellings compare │
│ catalog.py      read library levels, find the playing track  │
│ stats.py        library counts read from browse hierarchies  │
│ watch.py        NDJSON event pump, keepalive and reconnect   │
├─────────────────────────────────────────────────────────────┤
│ client.py       registry handshake, token storage, services  │
│ services.py     transport, browse, image wrappers            │
│ discovery.py    interfaces, unicast fallback, TCP identify   │
│ models.py       typed access to Core payloads, never KeyError│
│ skilltargets.py one row per agent and its skill path         │
├─────────────────────────────────────────────────────────────┤
│ moo.py          MOO/1 framing over WebSocket                 │
│ sood.py         UDP discovery                                │
│ config.py       XDG config, multi-Core, profiles             │
│ tokens.py       owner-only token file                        │
├─────────────────────────────────────────────────────────────┤
│ errors.py       one error type and the exit-code table       │
│ files.py        atomic file writes                           │
└─────────────────────────────────────────────────────────────┘
```

Dependencies point downward. `errors.py` is the error floor: every layer raises the
same error types, so it sits below even the protocol layer. `files.py` has no package
imports; config, tokens and image output all write through it. The CLI knows about
services; services know about MOO; nothing above MOO knows about WebSockets.

## Zero-config discovery

SOOD multicast is one packet on one interface, and it is often dropped: containers,
VLANs, WSL's NAT and VPNs all break it. `discovery.py` treats multicast as the first
phase, not the only one:

1. Every up IPv4 interface gets a multicast query with `IP_MULTICAST_IF` set, plus its
   own broadcast address.
2. A bounded unicast sweep covers the default-route interface's /24 (or the interface's
   subnet when narrower), then other interfaces, then the Tailscale peers read from
   `tailscale status --json`. Container bridges are skipped for unicast because a
   developer machine can have dozens; they still get the broadcast.
3. Hosts that stay silent get a TCP check of 9330 and a read-only `registry:1/info`.
   A Core that answers there is identified without registering or pairing.

The sweep is capped at 256 hosts and only ports 9003 (UDP) and 9330 (TCP) are touched.
When no Core is configured, `State.core_config` calls `auto_configure`: one Core is
saved and used, several raise `several_cores` with the candidates, none raises
`core_not_found` with the `--host` fallback. The Core's unique id is stored in the
config, so a later command can find it at a new address; `reconcile` does the same for
`discover`.

## Why a typed client instead of `roonapi`

`roonapi` (pyroon) is the library Home Assistant uses and it covers the same protocol,
but its PyPI release is from December 2023 and it is not typed. roonctl needs strict
types, precise timeouts, subscription control and a stable error model. The protocol is
small and documented, so roonctl implements MOO/1 directly:

- `moo.py` encodes `MOO/1 REQUEST|COMPLETE|CONTINUE` frames with `Request-Id` and
  `Content-Length` counted in UTF-8 bytes, and parses replies on a reader thread.
- Requests are synchronous: send, then wait for the matching `COMPLETE`. `CONTINUE`
  frames for a request are delivered to an optional callback (used for pairing).
- Subscriptions (`subscribe_zones`, `subscribe_queue`) register a handler keyed by the
  request id. A `COMPLETE Subscribed` resolves the subscribe request; later `CONTINUE`
  frames go to the handler; `Unsubscribed` ends it.
- Requests and replies are WebSocket **binary** frames carrying MOO text (the same
  opcode pyroon uses). A TEXT frame is accepted by the socket but Roon never answers it.

## Connection lifecycle

Every command is connect, act, exit:

1. `RoonClient.connect` opens one socket, asks `registry:1/info` for the Core id, then
   sends `registry:1/register` with the extension description and, if present, the
   token for that Core.
2. `Registered` carries a token when the Core issues or refreshes one; it is written to
   the token store. `Waiting` means a human must tap Enable; `Unauthorized` maps to exit
   code 4.
3. The command runs against `transport`, `browse` and `image` services.
4. The connection closes. Click's context close hook guarantees this even when a command
   raises.

There is no retry in any control path. A retried "next" is a double skip, and a retried
"play" can restart a track. If the reply is lost, the command fails with exit 8 and the
caller decides. `watch` is the sole exception: it is a long-lived stream, so it reconnects
and re-subscribes rather than ending on the first dropped socket.

## Errors

`errors.py` defines one exception type, `RoonctlError`, carrying:

- a stable machine `code` (`zone_not_found`, `auth_timeout`, `volume_unsupported`, ...),
- a human `message`, an optional `hint`, and structured `details`,
- an `ExitCode` from the documented table.

`cli.run` is the only place that prints an error. It emits one JSON object on stderr
when JSON mode is on (or a one-line message otherwise), never a traceback unless
`--verbose` is passed. Unexpected exceptions become `internal_error` with exit 1.

## Name resolution

Agents retry and guess; a silent pick between "Zone One" and "Zone One Upstairs" is
worse than an error. `resolve.match_one` tries, in order:

1. exact match, case-insensitive;
2. unique prefix;
3. unique substring.

More than one match at any stage raises `AmbiguousError` with the candidate list. A
zone also resolves through its outputs' names, because people say "the Zone One speaker"
when the zone is called something else. Output-name matches are deduplicated by zone.

## Volume

Roon reports volume on three scales: `number` (often 0–100), `db` (negative, sometimes
with headroom) and `incremental` (no absolute value). The CLI speaks percent and converts
at the boundary:

- `percent -> raw` uses the output's own `min`/`max` and snaps to its native `step`;
- `raw -> percent` is the inverse, clamped to 0–100;
- relative changes convert the percent delta into native units, rounding to at least one
  native step so "+1%" never becomes a no-op;
- `--step` sends `relative_step` for incremental controls that only accept steps.

`--dry-run` computes the exact raw value and reports `before_percent`/`target_percent`
without sending anything.

## Browse

Roon's browse API is a per-connection stack, not a tree query. `browsing.Browser` keeps
the stack explicit:

- `reset()` sends `pop_all`;
- `enter(item)` selects an item and expects a list level;
- `load_all()` pages through the current level with `browse:1/load` (100 items per page,
  bounded by `--limit`), so a target past the displayed page is still found;
- `walk(path)` enters each title in turn, and the final component must be a list, not an
  action (selecting an action starts playback).

`play_item` selects an item, lists its actions, chooses "Play Now" (or `--action`), and
selects that action. An item whose hint is `action` (an internet radio station, for
example) is itself the action; in `--dry-run` it is never selected, which is why
`--item-key` needs `--item-hint` for a safe plan.

## Watch

`watch` subscribes to zones (and optionally the queue), emits one JSON object per line,
and flushes each line. Heartbeats keep the stream visibly alive. SIGINT exits 0 with a
final `{"event": "end"}` line; `--duration` and `--max-events` bound a run for scripts
and agents.

`recv` does not fail on a half-open TCP link, so silence is the only signal available.
After `--keepalive` seconds without a frame, `watch` sends the Core's own
`com.roonlabs.ping:1/ping`. Two unanswered pings mean the connection is lost: it emits
`end.reason = "connection_lost"` and exits 3. With the default `--reconnect`, it first
replaces the socket (`--reconnect-attempts`, default 3), re-subscribes and emits a fresh
`snapshot`, so a Core restart or a NAT timeout does not silently produce heartbeats on
a dead stream. `--no-reconnect` fails as degraded instead.

A silent Core reaches exit 3 in about 19 s at the defaults, and about 12 s with
`--no-reconnect`: that is two `--keepalive` waits plus two `--ping-timeout` replies
(12 s), plus the bounded reconnect window (`keepalive + ping_timeout`, 7 s). The
defaults are deliberately patient because a high-latency link (Tailscale, a VPN, a
sleeping laptop) can take close to a second per round trip. For a fast failure pass
`--keepalive 1 --ping-timeout 1`, which brings the same exit to about 5 s (3 s with
`--no-reconnect`).

## Configuration and secrets

- Config is TOML at `$XDG_CONFIG_HOME/roonctl/config.toml`. Unknown keys are rejected so
  a typo cannot silently do nothing.
- Tokens are a separate JSON map (`core_id -> token`) at
  `$XDG_CONFIG_HOME/roonctl/tokens.json`, written atomically with mode 0600. `audit()`
  repairs a loose mode and reports it. Tokens never appear in `config show`, errors or
  logs.
- Multiple Cores and profiles are first-class; a profile is a named set of defaults
  (Core, zone, output, volume step), not a Roon profile.

## Testing

`tests/fake_core.py` is a real WebSocket server on loopback that speaks MOO/1, runs the
registry handshake (including `Waiting` and `Unauthorized`), keeps a browse stack,
answers transport calls, records every request, and can emit subscription events and
binary images. It parses requests with its own decoder, not `roonctl.moo`, so an encoder
and parser that agree only with each other cannot pass. It rejects TEXT frames, closes on
an unparseable request, records unknown requests and internal exceptions, and the `core`
fixture fails a test if any of those lists is non-empty. Tests drive the real client and
the real CLI entry point against it, so framing bugs surface without a Roon Core.

The default gate requires no network beyond loopback and no Roon. Live tests are marked
`live`, are opt-in, and restore the state they touch.

## Decisions

- **Official Extension API only.** Roon's port-9332 protocol is internal and not
  supported for third parties.
- **No daemon.** One process per command; `watch` is the only long-lived mode.
- **No retries.** Correctness over convenience in control paths.
- **The Core only.** roonctl talks to your Roon Core and to nothing else on the network:
  no outside service, account or key.
- **JSON by default when piped.** Human output is opt-in with `--human`, so scripts and
  agents get a stable document without extra flags.
- **Fail loudly on ambiguity.** Candidate lists instead of guesses.
- **Strict config.** Unknown keys are errors.
