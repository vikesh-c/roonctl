<!-- roonctl-skill-version: 1.1.0 -->

# roonctl reference

The full manual behind the roonctl agent skill. `roonctl skill show` prints the quick
start; this file prints with `roonctl skill show --reference`. Installed skill folders
also carry it as `reference.md` next to `SKILL.md`.

## Output and global flags

Control a Roon Core from the shell. Every command prints JSON unless stdout is a TTY;
add `--json` to force it. Failures print `{"error": {...}}` on stderr and exit non-zero.
The CLI opens a connection, acts, verifies what it can, and exits, so it is safe to call
per step.

Global flags work before or after the command name:

- `--json` / `--human` force JSON or the human view.
- `--compact` prints JSON on one line with no spaces after `:` and `,` (for example
  `{"zone_id":"z1","state":"playing"}`). The default pretty output is unchanged.
- `--terse` drops fields whose value is `null`, `""`, `[]` or `{}` (recursively) and
  keeps every value that is present. Actionable fields (`item_key`, `zone_id`,
  `three_line`, `hint`, `error.code`) are never empty, so they stay. Combine with
  `--compact` for the smallest output.
- `--dry-run` previews a state-changing command without sending it.
- `--zone`, `--core`, `--host`, `--port`, `--profile`, `--timeout`, `--config` and
  `--verbose` select the zone, Core, profile and timeouts.

## Setup, once per machine

```bash
roonctl discover                      # every interface, broadcast, unicast sweep, Tailscale
roonctl pair                          # then tap Enable in Roon > Settings > Extensions
roonctl status --json                 # authorized: true, zones: N
```

No config is required on a normal LAN: the first command sweeps every up interface,
falls back to unicast SOOD and a TCP 9330 check of the local /24s, also probes Tailscale
peers when `tailscale status --json` is available, and remembers the only Core it finds
by its stable unique id. Several Cores are listed and the command exits 6 with the
candidates; choose one with `roonctl config core add NAME --host HOST`. A Core on a
network with no route from this machine cannot be found: pass `--host`.
Store the token file where secrets live; it is written 0600 and never printed.

## Install this skill into other agents

```bash
roonctl skill targets                 # every agent, its path, status and docs source
roonctl skill install --target hermes # one agent
roonctl skill install --target detected
roonctl skill install --target all --dry-run
roonctl skill show --reference        # print this file
```

Skill targets receive two files in the skill folder: `SKILL.md` (the quick start above)
and `reference.md` (this file). Targets written as a single Markdown file (Aider) or as
a managed block inside `AGENTS.md` / `CLAUDE.md` receive the quick start only; the
reference stays one command away through `roonctl skill show --reference`.

Targets include Hermes, Claude Code, Cursor, Codex, the shared `~/.agents/skills`,
Antigravity, OpenClaw, Grok Build, oh-my-pi, pi, opencode, Gemini CLI, GitHub Copilot,
Windsurf, Cline, Roo Code, Kilo Code, Continue, Aider, Amp, Goose, Zed, Kiro, Qwen Code,
Crush, Factory Droid, Junie, Augment, Warp, Trae, Qoder, Letta Code and Mistral Vibe.
`all` skips archived products. Aider has no skill support, so it gets a plain conventions
file and the install output tells you how to reference it. An existing file that roonctl
did not write is never replaced without `--force`.

Installing writes the file; loading is the agent's job. Ten rows are load-proven:
Hermes, Codex, Gemini CLI, opencode, oh-my-pi, pi, OpenClaw, Grok Build, Goose, and
the shared `~/.agents/skills` path. Every one was listed by that agent's own
discovery code from a temporary install, with no new login. `roonctl skill targets
--json` marks those rows `load_proven`; the commands and versions are in
`docs/skill-load-proof.md`. Every other target is path-only: its path comes from the
vendor's current docs, but that product was not installed here to load it. Check
`confidence` and the docs URL in `roonctl skill targets` before relying on one.

## Orient before acting

```bash
roonctl commands --json               # every command, params, examples, exit codes
roonctl schema zone_list              # JSON Schema for an output shape
roonctl zones --json                  # zone ids, states, now playing, volume_percent
roonctl now --zone Office --json
roonctl outputs --json
```

Resolution is by id or name. A name must match exactly one object; otherwise the
command exits 6 (`ambiguous`) and lists candidates with ids. Prefer ids when scripting.
A zone can be given by `--zone`, a profile's saved zone or `ROONCTL_ZONE`; a profile
also stores a Core, output and volume step.

## Finding things: browse path first, search for discovery

When the album, playlist, artist or track is already known by name, go straight to it
with a browse path. `browse`, `play`, `action` and `play-all` resolve the path through
the whole level, however long: an item at position 2,000+ in a 2,500-item list still
resolves. Names are matched after folding non-breaking spaces, curly quotes and dashes
to their plain equivalents, so an ASCII title or zone name resolves against Roon's
typography.

```bash
roonctl browse --json                             # top of the browse tree
roonctl browse Library Albums --limit 20 --json
roonctl browse Library Albums --match "Album Name" --json
roonctl browse Library Tracks --offset 2500 --limit 20 --json
roonctl browse --hierarchy playlists --all --json
roonctl browse --hierarchy settings --json            # Profile, Display Settings on 2.75
roonctl albums --match "album" --json
roonctl play --zone Office Library Albums "Album Name"
roonctl action --zone Office Library Albums "Album Name" --action "Queue"
roonctl play-all --zone Office --hierarchy albums --match "Artist Name" --dry-run
```

Keep `search` for discovery: an unknown spelling, a track you cannot place, or when you
do not know which album it is on. Search is slower than a browse path (the Core's search
often takes about half a second and can spike near a second), the Core shares one search
result across every client, and roonctl refuses a result that does not match the query.

```bash
roonctl search "artist" --json
roonctl play --zone Office --search "test album" --type album
roonctl play --zone Office --search "test artist two" --type artist
roonctl action --zone Office --search "test album" --type track --action "Add Next"
roonctl play-radio --zone Office --search "test artist"
```

`browse` never runs an item's action: selecting an item whose `hint` is `action` is
refused, because selecting one can start playback. Use `play` or `action` for that.
`browse --item-key` requires `--item-hint` taken from the item's own output; `list` and
`action_list` are accepted and `action` is refused. Every field of an
item is filterable: `--match` searches all fields, `--match-title`, `--match-subtitle`
and `--match-field path=text` narrow one, `--exclude*` removes, and `--regex` treats the
pattern as a regular expression. `--regex` applies to every filter in the same command,
so a literal title containing regex punctuation (`.`, `(`, `)`, `+`, `?`, `[`) must be
escaped or used without `--regex`. A filter that matches no item is named in the
command's `warnings`. Dotted paths reach nested fields
(`input_prompt.prompt`); `browse --json` shows the paths it saw when nothing matches.
`browse --input` feeds text to an `input_prompt` row when the current level has one;
Roon 2.75's Settings hierarchy has no search row, so use `roonctl search TEXT` for a
library search.

## Play and control

```bash
roonctl play --zone Office Library Albums "Test Album"
roonctl play --zone Office Library Tracks "Test Track" --match-subtitle Test Rapper
roonctl play --zone Office Library Tracks --match-title "Test Track" --index 1
roonctl play --zone Office --item-key 1234 --action "Play Now"
roonctl play --zone Office --item-key 1234 --dry-run --json
roonctl play-radio --zone Office --item-key 1234
roonctl action --zone Office Library Albums "Test Album" --action "Queue"
roonctl action --zone Office --item-key 1234 --action "Queue"
roonctl play-all --zone Office Library Tracks --match-subtitle "Test Artist" --shuffle
roonctl play-all --zone Office TIDAL "Your Favorites" Tracks --match-title "Test Song" --limit 5
roonctl resume --zone Office
roonctl seek --zone Office --to 90
roonctl shuffle toggle --zone Office
roonctl loop loop_one --zone Office
roonctl volume --zone Office --set 40
roonctl volume --zone Office --by -5
roonctl volume --zone Office --step +1
roonctl mute toggle --zone Office
roonctl transfer --from Office --to "Zone Two"
roonctl group Office Desk
roonctl ungroup Office Desk
roonctl play-from-here 12 --zone Office
roonctl play-from-here --position 3 --zone Office
roonctl art --zone Office --out cover.jpg
roonctl image --key IMAGE_KEY --original --out cover.jpg
```

`--search` drills from the best hit (or from `Albums`/`Artists`/`Tracks`/
`Playlists` when `--type` is set) into the item's action list, then runs the action.
Without `--type`, `play` prefers an album or artist's Play action over a track row;
`play-radio` wants `Start Radio`; `action` wants the exact title you pass.

Roon's search engine is shared by every client on the Core, so a search can return
another client's list (its subtitle still echoes the query). roonctl checks the result
rows against the query, retries briefly, and refuses with `search_results_unrelated`
rather than acting on a list that does not match; `no_search_results` means the Core
found nothing. After a real action it reads the zone back: a play must name the planned
item and a queue must grow, or the command fails with `action_not_verified`. A `--type`
group that the Core did not return falls back to the top hit only when that hit is a
single track, and says so in `warnings`; otherwise the error names the groups it did
get. Spelling the artist in the query is what keeps the match exact.

`play`, `play-radio` and `action` also accept a browse path of titles, as above. A
browse path is searched through the whole level, however long. `action` opens an item's
action menu when the named action lives there (an album's `Play Album` holds Queue and
Start Radio).

Two items can share a title (`Test Track` by Test Rapper and by Test Singer). The ambiguity error
lists both with their subtitles and a hint that works: add `--match-subtitle TEXT` to
pick by the artist line, or replace the title with `--match-title TEXT` and add `--index N`
to pick a zero-based position among the matches. Both are resolved inside the same
command, so no item key outlives its session. The same filters and `--index` work on
`play`, `play-radio` and `action`.

`play-all` reads the whole level, applies the same filters, optionally shuffles the
matched set locally, then plays the first match and queues the rest by default. Modes:
`--action play-now-then-queue` (default), `queue`, `add-next`. `--limit` caps the
selected set; `--match`, `--match-title`, `--match-subtitle`, `--match-field`,
`--exclude*` and `--regex` narrow it; `--search` with `--type` starts from a search
result instead of a path. `--dry-run` prints the matched and selected sets and sends
nothing. `--search` runs the same row check as `play` (a foreign list is retried, then
refused), the list is re-read and every row re-found by title before anything is
selected, and the zone is read back afterwards: a Play Now must show its item and the
queue must hold what was queued, or the command fails with `action_not_verified`.
`play-all` only queues items that actually offer the needed action; rows it must skip
are reported with a reason.

**Queue warning:** `play` with Play Now (and Play Album / Play Artist) replaces the
zone's current queue, and `transfer` replaces the destination zone's queue. Roon has no
queue restore, so a queue you care about is lost. Use `action --action Queue` or
`Add Next` to add without replacing, and use `--dry-run` first.

State-changing commands accept `--dry-run`, which resolves everything and prints the
plan without sending it. Use it before anything audible.

An `item_key` is scoped to the live browse stack, so a key printed by `search` is not
valid in a later process. Use `play`, `play-radio`, `action` or `play-all` with
`--search` to resolve and act in one connection, or use a stable browse path. When two
items share a title, use the field filters and `--index` described above instead of
trying to carry a key between processes.

## Transport, zone and config commands

The commands the sections above do not show, so an agent can find them without
`commands --json`. They take the global flags above, and the state-changing ones take
`--dry-run`.

```bash
roonctl pause --zone Office                  # also: playpause, stop, previous
roonctl pause-all                            # every zone, one request; --zone cannot narrow it
roonctl auto-radio on --zone Office          # on, off or toggle Roon Radio's continuation
roonctl standby --output Desk                # also: toggle-standby, convenience-switch
roonctl config show                          # effective config, never tokens
roonctl config path                          # config and token file paths
roonctl config init                          # empty config file; refuses to overwrite one
roonctl config core list                     # also: config core add NAME --host HOST, config core use NAME, config core remove NAME
roonctl config profile list                  # also: config profile add NAME, config profile use NAME, config profile remove NAME
roonctl skill path                           # path of the bundled SKILL.md
```

## Discover: stats, radio-now

Two commands that answer "what is in my library" and "play more like this". Both talk
only to the Core.

```bash
roonctl stats --json                     # --top N (default 10)
roonctl radio-now --zone Office --dry-run
```

**`stats`** reads Roon's browse hierarchies once each, so it works from any machine that
reaches the Core. It reports counts of tracks, albums, artists, composers, genres and
playlists; the artists you own the most tracks and albums of (`--top N`); and the genre
breakdown. A track counts toward its first credit (Roon lists performers first), a name
with commas (`Earth, Wind & Fire`) is read as one artist when the library owns it, and
`Various Artists` counts as an album artist. Roon's API has no plays, years or file
formats, so `unavailable` lists them and none is guessed.

**`radio-now`** starts Roon Radio from the track the zone is playing. It reads the zone's
now-playing title and artist, finds the one library track with that title (case,
punctuation and remaster labels ignored; an identical title wins over a folded one)
whose first credit is the playing artist and that credits the rest of the artist line,
and runs its `Start Radio` action; no Core-wide search is used. A song that only credits
the artist as a writer or producer does not match, and identical rows are copies (the
first is used, with a warning). A streamed track, or two different library tracks that
both fit, exits 5 (`now_not_resolvable`) or 6 (`ambiguous_now_playing`) instead of
guessing; use `play-radio --search` for those. It **replaces the zone's queue**: run
`--dry-run` first.

## Watch

```bash
roonctl watch --zone Office --json
roonctl watch --queue --max-events 5 --json
roonctl watch --outputs --duration 30 --json
roonctl watch --duration 30 --json
```

NDJSON, one event per line: `snapshot`, `zone`, `seek`, `queue`, `output`,
`zone_removed`, `output_removed`, `heartbeat`, `end`. `--outputs` streams every output
and cannot be combined with `--zone`; `--queue` needs `--zone`. Pipe through `jq -c` or
read line by line. SIGINT ends it cleanly.
`end.reason=connection_lost` with exit 3 means the Core dropped the stream: Roon
allows one live registration per extension id, so another `roonctl` command replaces a
live `watch`. Do not run commands concurrently with a watch that must stay connected.

A watch tells a quiet Core from a dead one with the Core's own ping: after
`--keepalive` seconds of silence it pings, and two unanswered pings end the stream.
A silent Core reaches exit 3 in about 19 s at the defaults, and about 12 s with
`--no-reconnect`. For a fast failure pass `--keepalive 1 --ping-timeout 1`, which
brings the same exit to about 5 s (3 s with `--no-reconnect`).

## Exit codes

`0` ok · `2` usage · `3` connect · `4` auth · `5` not found · `6` ambiguous ·
`7` unsupported · `8` timeout · `9` refused · `10` protocol.

Read `error.code` and `error.hint`; both are stable. Common fixes: `zone_required`
(pass `--zone` or set a profile), `auth_required` (`roonctl pair`), `zone_not_found`
(`roonctl zones`).

## Roon API limits (not roonctl bugs)

- No remove-from-queue and no clear-queue; the transport API has no such requests.
- Roon user profiles cannot be switched by extensions.
- Smart playlists may not be browsable.
- Which actions an item offers (`Play Now`, `Queue`, `Start Radio`, ...) depends on the
  item and the Core; inspect with `browse` and pass the exact title to `--action`.
- Volume is percent in roonctl; Roon's native scale can be `number`, `db`, or
  `incremental`. `--step` uses native steps.
- Roon allows one live registration per extension id. A second `roonctl` process
  replaces the first connection, so commands and `watch` cannot overlap for long.
- `transfer` copies the source queue into the destination and replaces the
  destination's queue; the API has no undo.
- `play` with Play Now (or Play Album / Play Artist) also replaces the zone's queue.
- There is no liked/favourite flag in the API. TIDAL "Your Favorites" is the streaming
  service's liked list; filter that level (`--match-title`, `--match-subtitle`) to act
  on "my liked X". No library add/like method exists for any client.
- Radio cannot be started from the now-playing object: `transport` has no radio method
  and `now_playing` is text-only. The only radio primitive is the `Start Radio` action
  on a browse item, which `play-radio` uses after resolving a path or search hit, and
  `radio-now` after finding the playing track in the library.
- The API has no play counts, years, file formats or credits beyond the track's subtitle,
  so `stats` cannot report them.
- The API does not expose the signal path (bit depth, sample rate, DSP), lyrics, Focus
  filters, or browse-side sort/filter. roonctl filters locally after reading a level.
- Roon does not acknowledge `play_from_here`: no COMPLETE and no CONTINUE, though the
  jump happens. `roonctl play-from-here` therefore reads the whole zone queue first and
  takes either a real `queue_item_id` or `--position N` (1-based, from `roonctl
  queue`), never a position mistaken for an id: an id that is not in the queue exits
  5 with the valid ids, and `--position` past the end exits 5 too. The Core's own
  `queue_items_remaining` sizes the read, so a queue longer than 1,000 rows is still
  validated in full. After sending, it verifies the now-playing item and exits 9
  (`action_not_verified`) if the zone did not move, so a silent no-op is never reported
  as success.
- `internet-radio` shows the Core's `My Live Radio` tree. If the library has no saved
  stations the Core returns one `No Results` placeholder row; that is an empty library,
  not a browse failure.

## Safety

An agent never starts audible playback without the user's explicit request. Preview a
play or a control change with `--dry-run` and wait for the go-ahead before sending it.

Only touch zones the user names. Before an audible test, record zone state, volume and
queue position; restore them afterwards. Do not run `group`, `ungroup`, `transfer` or
`standby` without explicit approval: they change what other people hear.
