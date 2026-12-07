# Roon API coverage

This is the parity audit for roonctl 1.0.0: every method Roon's public Extension API
offers to a client, and the exact roonctl command that reaches it. It was checked
against the official sources and a live Core, not against guesswork.

- Sources: the RoonLabs Node.js reference implementations for
  `com.roonlabs.transport:2`, `com.roonlabs.browse:1` and `com.roonlabs.image:1`
  (`node-roon-api`, `node-roon-api-transport`, `node-roon-api-browse`,
  `node-roon-api-image`), plus the sibling services.
- Live Core: a Roon Core on a private network (Roon 2.75 build 1727), reached over a VPN.
- Date: 2026-12-04.

Legend: **CLI** is the command that reaches the API. "API gap" means no client can do it
through the public API; "not exposed" means the API can do it but roonctl deliberately
does not surface the low-level knob, with the reason given.

## Services

| Service | Direction | Covered by roonctl |
| --- | --- | --- |
| `com.roonlabs.transport:2` | Core → client | Yes — every method and subscription below |
| `com.roonlabs.browse:1` | Core → client | Yes — browse, load, every documented option except session internals |
| `com.roonlabs.image:1` | Core → client | Yes — `image`, `art`, including original-size fetches |
| `com.roonlabs.settings:1` | extension → Core | Not applicable — this is how an extension draws its own settings page in Roon; roonctl is a client, not an extension |
| `com.roonlabs.status:1` | extension → Core | Not applicable — status text for an extension's own row in Roon |
| `com.roonlabs.source-control:1` | extension → Core | Not applicable — how a source device reports itself to Roon; roonctl controls sources, it is not one |
| `com.roonlabs.volume-control:1` | extension → Core | Not applicable — how a volume device reports itself to Roon |

The four "not applicable" services are the extension side of the API: they describe how
a *device or extension* registers itself with the Core. roonctl speaks the client side
only, so their absence is not a coverage gap.

## Transport (`com.roonlabs.transport:2`)

| API method | Arguments | roonctl |
| --- | --- | --- |
| `get_zones` | — | `zones`, `now` |
| `get_outputs` | — | `outputs` |
| `control` | `zone_or_output_id`, `play` | `resume` |
| `control` | `pause` | `pause` |
| `control` | `playpause` | `playpause` |
| `control` | `stop` | `stop` |
| `control` | `next` | `next` |
| `control` | `previous` | `previous` |
| `seek` | `relative` seconds | `seek --by N` |
| `seek` | `absolute` seconds | `seek --to N` |
| `change_volume` | `absolute` | `volume --set`, `volume --raw` |
| `change_volume` | `relative` | `volume --by` |
| `change_volume` | `relative_step` | `volume --step` |
| `mute` | `mute`/`unmute` per output | `mute on`, `mute off`, `mute toggle`, `mute --output` |
| `mute_all` | `how` | `mute on|off|toggle --all` |
| `pause_all` | — | `pause-all` |
| `standby` | `output_id`, `control_key?` | `standby --control-key` |
| `toggle_standby` | `output_id`, `control_key?` | `toggle-standby --control-key` |
| `convenience_switch` | `output_id`, `control_key?` | `convenience-switch --control-key` |
| `group_outputs` | `output_ids` | `group` |
| `ungroup_outputs` | `output_ids` | `ungroup` |
| `transfer_zone` | `from_zone_or_output_id`, `to_zone_or_output_id` | `transfer` |
| `change_settings` | `shuffle` | `shuffle on|off|toggle` |
| `change_settings` | `loop` (`loop`, `loop_one`, `disabled`, `next` = advance one mode) | `loop loop|loop_one|disabled|next` |
| `change_settings` | `auto_radio` | `auto-radio on|off|toggle` |
| `play_from_here` | `zone_or_output_id`, `queue_item_id` | `play-from-here` (no acknowledgement; see limits) |
| `subscribe_zones` | — | `watch` (and the snapshot of every command via `zones`) |
| `subscribe_queue` | `zone_or_output_id`, `max_items` | `queue`, `watch --queue` |
| `subscribe_outputs` | — | `watch --outputs` |

`zone_by_zone_id`, `zone_by_output_id` and `zone_by_object` are client-side lookups in
the reference library, not Core methods. roonctl resolves the same way: every zone and
output command accepts a name, prefix or id and reports ambiguity instead of guessing.

The zone object's capability flags (`is_previous_allowed`, `is_next_allowed`,
`is_pause_allowed`, `is_play_allowed`, `is_seek_allowed`) are passed through unchanged
by `zones --json`, so an agent can check before calling. Roon reports `loop` as
`disabled`, `loop` or `loop_one`; its `next` value advances one mode rather than naming
one, so `roonctl loop next` resolves the following mode and verifies the zone reached
it. `volume.type = incremental` is reported and `volume --set` fails
with a hint to use `--step`, which maps to `relative_step`.

## Browse (`com.roonlabs.browse:1`)

| API method | Arguments | roonctl |
| --- | --- | --- |
| `browse` | `hierarchy` | `browse --hierarchy`, `albums`, `artists`, `tracks`, `genres`, `composers`, `playlists`, `internet-radio` |
| `browse` | `item_key` | `browse --item-key` (navigation only), and every `play`/`action` path descent |
| `browse` | `input` | `browse --input` (and `search`, which sends the query as input) |
| `browse` | `zone_or_output_id` | the global `--zone`, sent on every browse and load |
| `browse` | `pop_all` | `Browser.reset()` — every command starts by resetting its own session |
| `browse` | `pop_levels` | Not exposed: the browser abstraction pops exactly the levels it descended |
| `browse` | `refresh_list` | Not exposed: `refresh_list` re-sends a stale list unchanged (the Core does not re-run the search), so every command reloads the level it needs instead |
| `browse` | `set_display_offset` | Not exposed: `load` offset/count is the paging contract |
| `browse` | `multi_session_key` | Not exposed: sessions are per-process; see the item-key note below |
| `load` | `offset`, `count` | `browse --offset/--limit/--all/--max-items`, and internal paging |
| `load` | `hierarchy`, `multi_session_key` | hierarchy is sent on every load; multi_session_key is not used |

Item fields are passed through without loss: `title`, `subtitle`, `image_key`,
`item_key`, `hint` (`null|action|action_list|list|header`) and `input_prompt`. `browse`
also reports the raw `list` block (`title`, `count`, `level`) under `"list"` so an agent
can see whether a level is complete.

The documented hierarchies are `browse`, `playlists`, `settings`, `internet_radio`,
`albums`, `artists`, `genres`, `composers` and `search`. `--hierarchy` accepts any name
and the Core refuses unknown ones with `InvalidHierarchy`, which roonctl reports as a
protocol error; there is no client-side allow-list to drift.

### Item keys are session-scoped

On the live Core an item key looks like a short numeric `level:item` string. It is valid
only for the browse session that produced it: passing it to a later process fails with
`InvalidItemKey` (confirmed live; the 0.1.4 handoff records the same). That is why every
roonctl command resolves the item and acts on it in one connection, and why the
disambiguation paths are filters and positions rather than stored keys.

## Image (`com.roonlabs.image:1`)

| API option | roonctl |
| --- | --- |
| `image_key` | `image --key`, `art` (from `now_playing.image_key`) |
| `width`, `height` | `--width`, `--height` (default 500 × 500) |
| `scale` (`fit`, `fill`, `stretch`) | `--scale` (default `fit`) |
| `format` (`image/jpeg`, `image/png`) | `--format` (default JPEG) |
| no size options (original size) | `--original` |

The reference documentation says an omitted scale returns the image at original size;
`--original` now sends exactly that, omitting `width`, `height` and `scale`, instead of
forcing a resize. The HTTP `/api/image` shortcut is equivalent to the WebSocket method
and is not separately exposed.

## What roonctl adds on top of the API

The API gives a client a browse tree and per-item action lists. It does not give it
filters, ordering, or bulk operations. roonctl layers these locally, without inventing
protocol:

- **Field filters** (`--match`, `--match-title`, `--match-subtitle`, `--match-field`,
  `--exclude*`, `--regex`) flatten every field of every item to a dotted path and match
  text case-insensitively after folding typographic characters. New Core fields become
  filterable without a code change.
- **`play-all`** reads the whole level, filters it, optionally shuffles it locally, and
  then plays the first match and queues the rest (or queues/adds all of them). Roon's
  own shuffle setting is untouched; the queue contains exactly the matched items.
- **Disambiguation** for a single item: field filters narrow the level, and `--index N`
  selects a zero-based position in the filtered level. Both are resolved inside the one
  command, so no item key outlives its session. `play`, `play-radio` and `action` all
  take the same options. The ambiguity error names a hint that works:

  ```console
  $ roonctl --dry-run action --zone "Zone A" TIDAL "Your Favorites" Tracks "Shared Title" --action Queue
  {"error": {"code": "ambiguous_item", "message": "2 items are called 'Shared Title'", ...,
             "hint": "add --match-subtitle TEXT to pick by its artist line, or replace the title with --match-title TEXT and add --index N to pick its zero-based position among the matches",
             "details": {"candidates": [{"subtitle": "Artist One, ..."}, {"subtitle": "... Artist Two, ..."}]}}}
  $ roonctl --dry-run action ... Tracks "Shared Title" --match-subtitle "Artist One" --action Queue   # exit 0
  $ roonctl --dry-run action ... Tracks --match-title "Shared Title" --index 1 --action Queue        # exit 0
  ```

## Liked items and "my liked X"

There is **no liked/favourite flag in the API**. Browse items carry only `title`,
`subtitle`, `image_key`, `item_key`, `hint` and `input_prompt`; neither
`node-roon-api-browse` nor a live item exposes a library/favourite boolean, and there is
no library-mutation method (add to library, like, unlike) in any public service.

TIDAL's **"Your Favorites"** (under `browse TIDAL "Your Favorites" Tracks`) is the
streaming service's liked list. Filtering that level is therefore the supported way to
ask for "my liked X":

```console
roonctl play-all --zone "Zone A" TIDAL "Your Favorites" Tracks --match-title "Track Title" --shuffle
roonctl play-all --zone "Zone A" TIDAL "Your Favorites" Tracks --match-subtitle "Artist Name"
```

A local library's "liked" equivalent, if the Core exposes one, will appear as fields on
the browse items and be filterable the same way. No separate flag is promised.

## Radio from the now-playing item

There is **no transport or browse route that starts radio from the now-playing object**.
`transport:2` has no radio method; `now_playing` carries only seek position, length,
image key and display lines; `browse` has no "current item" selector. The only radio
primitive in the API is the **`Start Radio` action on an item's browse action list**.

roonctl's `play-radio` uses exactly that primitive, after resolving a browse path or a
search hit. Starting radio from *whatever is currently playing* would require a browse
item for the current track, which the API does not expose; the public workaround is to
resolve the same track through the library or the streaming-service list and call
`play-radio` on it. `auto_radio` (`auto-radio on`) continues Roon Radio after the queue
ends, which is a different control.

## API gaps no client can close

These are limits of the public API, confirmed in the reference sources and on the live
Core. They are reported in `README.md` and the bundled skill, not worked around with the
private port-9332 protocol.

| Capability | Why it is missing |
| --- | --- |
| Queue mutation (remove, clear, reorder) | No method in `transport:2`. `play_from_here` jumps the queue but does not edit it. |
| Signal path: bit depth, sample rate, DSP, format | Not in `now_playing` or any zone field. Roon's own feature-request threads confirm it. |
| Lyrics | No field or service. |
| Library mutation: add to library, like/favourite, add to playlist, create playlist | No method in any public service. |
| Focus filters, smart-playlist editing | Not exposed; some smart playlists are not browsable at all. |
| Sorting or filtering inside browse | The browse API has no sort/filter option (RoonLabs/node-roon-api issue #22, open since 2020). roonctl filters locally after reading the level. |
| Starting radio from the now-playing item | No API route; only the `Start Radio` action on an item. |
| Roon profile switching | Not exposed by the API. roonctl profiles are CLI defaults. |

## Verification log

| Check | Result |
| --- | --- |
| Reference methods extracted from all eight RoonLabs repos (four are extension-only services roonctl does not use) | 16 transport requests, 3 subscriptions, 2 browse requests, 1 image request |
| `roonctl commands --json` vs this table | Every transport/browse/image method has a command; the spec test keeps `COMMANDS` and the click tree in step, and both were checked against this table |
| Live `zones --json` on a read-only zone | `is_*_allowed` flags present and passed through |
| Live ambiguity, read-only `--dry-run` | exit 6, two candidates with subtitles, working hint |
| Live `--match-subtitle` dry run | exit 0, action `Queue`, no request sent |
| Live `--match-title` with `--index` dry run | exit 0, the indexed row selected, no request sent |
| Live `play-all` filtered dry run | the matched set and the Play Now + Queue plan are exactly the selected rows, no request sent |
| Live audible `play-all` on one approved zone | played the first selected row, queued the rest, queue held exactly the plan; volume unchanged; paused afterwards; every other zone unchanged |
| Live single-track audible run on one approved zone | `state_after: playing`, then paused; every other zone unchanged |
| Audible tests | Two short `play-all` runs on one approved zone; every other live probe was a read or `--dry-run` |
