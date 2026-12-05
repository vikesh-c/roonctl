# Live test matrix

Evidence from real Cores, anonymised: the hosts, zones, library contents and account
names are removed. `Zone A` and `Zone B` are two ordinary playback zones; `Core A` is the
Core those runs used.

## 1.0.0 release check (read-only)

Run on 2026-12-05 with the 1.0.0 tree against `Core A` (Roon 2.75 build 1727). The
release changes the registration contact — publisher `roonctl (community)`, no email
address, website pointing at the repository — while `extension_id` stays
`com.roonctl.cli`. `roonctl status --json` reported `authorized: true` with 10 zones and
10 outputs, and `roonctl zones --json` returned all 10 zones. The stored token still
authorises after the contact change, so no re-approval is needed.

## 0.1.3 base matrix

Base 62-command matrix run on 2026-12-04 against `Core A` (Roon 2.75 build 1727), client
`roonctl 0.1.1`, 9 zones. The audible rows were re-run the same day on `roonctl 0.1.3`
with 10 zones present (a group zone; unchanged by the tests), after two fixes found by
this testing: `toggle-standby` now sends the required `control_key` (0.1.2) and
`play-from-here` no longer waits for an acknowledgement Roon never sends (0.1.3).

**House rule:** the first pass was silent (`--dry-run` only). Audible tests ran on
**Zone A** and **Zone B** only. Every other zone, including a streamer output that was
read-only, stayed untouched. Before and after every state-changing command the runner
read all 9 zones; no other zone changed. Both approved zones end paused with volume,
mute, shuffle and loop restored. Queue contents on both approved zones changed, because
Roon has no queue restore (accepted).

| Group | Commands | Result |
| --- | --- | --- |
| Discovery and config | `discover`, `pair`, `status`, `config` and its subgroups | pass, except `discover` found 0 Cores across a VPN: SOOD multicast does not cross it, while unicast commands work (the reason 0.3.0 adds unicast fallback) |
| Transport control | `pause`, `playpause`, `stop`, `next`, `previous`, `play`, `play-radio`, `action`, `seek`, `shuffle`, `loop`, `volume`, `mute`, `pause-all`, `play-from-here` | pass on the approved zones; state, volume, mute, shuffle and loop restored |
| Device limits | `standby`, `toggle-standby`, `convenience-switch` | exit 9 `core_refused: NotSupported`; the outputs report `supports_standby=false` and have no convenience switch; state unchanged |
| Grouping | `group`, `ungroup`, `transfer` | `group` refused client-side with `not_groupable` (exit 7) because the outputs advertise an empty `can_group_with_output_ids`; `transfer` passed both ways on the approved zones |
| Browse | `browse`, `albums`, `artists`, `tracks`, `genres`, `composers`, `playlists`, `internet-radio`, `search` | pass; pagination, offsets and deep levels returned the expected counts and items |
| Read state | `zones`, `outputs`, `now`, `queue` | pass; capability flags and state fields passed through |
| Image | `art`, `image` | pass; identical bytes for the same image key |
| Introspection | `commands`, `schema`, `skill` and its subgroup | pass; 62 command entries at 0.1.3, 64 at 0.2.0 |

Summary: 62/62 commands covered, 0 failures. 57 pass, 3 device limits, 1 API limit, 1
dry-run-only (`ungroup`: nothing was grouped). `internet-radio` returned one
non-selectable `No Results` row because the library had no saved stations, not because of
a browse bug.

## 0.1.4 read-only regression pass

Run on `Core A` with the 0.1.4 worktree, against the same zones. Every row was a read or
`--dry-run`; no control frame was sent and no zone changed state. It covered:
path resolution to a deep browse row, an action that lives inside an album's action menu,
a radio start from a path, a playlist whose stored name has a trailing space, offsets
past 2,500 items, a non-breaking-space title, a curly apostrophe in a zone name, and reads
on the untouchable streamer zone. All passed. The audible matrix above remains the record
for the command surface; 0.1.4 changed only which item a path or offset resolves to.

## 0.2.0 live pass

Run on `Core A` with the 0.2.0 worktree (64 commands). The streamer zone stayed read-only.
The audible test ran only on **Zone A**, at its existing volume, and ended paused with
every other zone unchanged. It covered:

- an ambiguous track title: exit 6 with two candidates and a working `--match-subtitle`
  and `--match-title` + `--index` hint, then both disambiguation forms as dry runs;
- filtered `play-all`: the dry run's matched and selected sets equalled the audible
  run's played and queued rows, the queue held exactly that plan, and volume was
  unchanged;
- a single-track audible run whose `state_after` was `playing`, then paused;
- capability flags present in `zones --json`.

## 0.2.2 pass

Gate green with fake-Core tests for the shared search-row guard and for `play-all`; live
checks were read-only `zones`/`now`/`search` plus `play-all --search --dry-run` for two
queries. No state-changing or audible command was sent.

## 0.3.0 discovery and skill pass

Live discovery was read-only, with a temporary config directory and no saved Core.
`discover --dry-run --json` from that empty config found one Core on 2026-12-04:

- source `tailscale` (the Core was reachable only over a VPN; SOOD multicast is blocked
  on the WSL host), one Core, exit 0, 5.2 s, 266 hosts and 19 interfaces searched;
- the dry run wrote no config file. The next command (`status --json`) discovered the
  same Core, wrote it to the temporary config with its Roon `unique_id`, exited 0 and
  reported `authorized: false` and `auto_discovered: true`, which is the pairing prompt
  without a token.
- No state-changing or audible command was sent to any zone. Pairing was not attempted
  against the real Core; pairing tests use the fake Core.

The exact command sequence and JSON are in the task handoff and PR body.

Fake-Core tests cover multi-interface SOOD sends, the unicast fallback, the TCP 9330
registry probe, first-run auto-configuration, ambiguity across several Cores, and
following a remembered Core's unique id to a new address.

**Skill targets.** Every path was checked against its own documentation on 2026-12-04.
Load-proven with the agent's own loader on this machine: Hermes (`hermes skills list`),
Codex (`codex debug prompt-input` shows the skill in the model-visible list), Gemini
CLI (`gemini skills list`), opencode (`opencode debug skill`), oh-my-pi (`omp skill
list --json`), pi (system prompt captured from a local stub provider), OpenClaw
(`openclaw skills list --json`), Grok Build (`grok inspect`), and Goose (`goose skills
list`). The shared `~/.agents/skills` path was loaded by Codex, Gemini CLI and Goose.
Versions, commands and output are in `docs/skill-load-proof.md`. The other targets are
path-only: the vendor docs give the path, but that product was not installed here to
load it. `roonctl skill targets --json` marks the ten rows with `load_proven` and every
row with its docs URL and confidence.

**No personal data.** Docs, README, skill and tests use generic zones, hosts and library
placeholders; the bundled client's publisher metadata carries no email address and
points at the repository.

## 0.6.1 live schema, watch and audible pass

Run on 2026-12-05 against `Core A` (Roon 2.75 build 1727), client `roonctl 0.6.1`
installed with `uv tool`, 10 zones (one a group zone). `Zone A` and `Zone B` are the two
ordinary playback zones the audible rows used; the streamer output and every other zone
were read-only.

**Read-only schema corpus.** Every read output was validated against the JSON Schema it
publishes:

- `status`, `zones`, `outputs`, `config show`, `commands` and `schema`;
- `now` and `queue` for all 10 zones;
- `browse` at the top, all six top-level hierarchies, the Library's Albums/Artists/
  Tracks/Composers levels, all seven shortcut lists, two searches (one with hits, one
  empty) and an offset past 2,500;
- `watch` (all zones) and `watch --queue` snapshots.

47 single documents and two watch streams passed with **0 schema violations and 0
protocol errors**. Two browse paths that do not exist on this Core (`Library/Genres`,
`Library/Playlists`) exited **5** `item_not_found`, and `watch --queue` without a zone
exited **2** `zone_required` with a JSON error on stderr; both are the documented
behaviour. The corpus covers **352 distinct paths**; every null was one of the optional
fields the schemas allow (`now_playing.seek_position`, `image_key`, `subtitle`, `input`,
`list.subtitle`/`image_key`/`display_offset`, `core.unique_id`, `default_profile`,
`error`, and the `choices`/`default`/`help` of command parameters). `Required` keys
(`zone_id`, `display_name`, `output_id`, `queue_item_id`, `title`, `core_id`,
`BrowseResponse.action`) were present on every real payload; the eight outputs that
report volume all validated (`number`, numeric `min`/`max`/`value`/`step`, boolean
`is_muted`), and the two outputs without volume control omit `volume`.

**Watch failure tail.** The normal stream opened with one snapshot and ended with
`end.reason=duration`, exit 0. The silent-Core tail was measured through a local TCP
proxy to the real Core that stops forwarding while holding the client socket open —
the half-open case a NAT timeout or VPN drop produces. From the last Core frame, the
watch pings twice and gives up after **12.2 s**; the process exits 3 with
`end.reason=connection_lost` at **14.9 s** with `--no-reconnect` and **16.4 s** with
reconnect (three refused replacement attempts). Both are inside the documented bounds
(12 s detection, 19 s with reconnect). No zone was touched.

**Audible regression.** Both approved zones were set to **10% absolute** and read back
before the first play. The matrix covered, on `Zone A` unless noted:

| Check | Result |
| --- | --- |
| `play --search` album, dry run vs real | pass; both name the same item and the zone showed it |
| `play-all` TIDAL "Your Favorites" Tracks `--match-subtitle "fleetwood mac" --shuffle --limit 3` | pass; 4 matched, 3 selected, 3 queued and played |
| `next`, `previous` | pass; the now-playing row moved and the queue count followed |
| `playpause` pause and resume, `pause` | pass |
| `play-from-here` with a real `queue_item_id` | pass; the queue jumped to the requested row |
| `transfer` Zone A -> Zone B and back, while playing | pass; playback followed the destination each way |
| `mute toggle` twice | pass; `is_muted` true then false |
| `play --search` track and artist, dry run vs real | pass; the planned item equalled the executed item |

27 wrapper steps, 0 failures. Both zones end **paused at 10%, unmuted**. All 10 zones
were read before and after every state-changing step and compared as whole documents;
**no other zone changed**. Queue contents on the two approved zones changed, because
Roon has no queue restore. Two non-test volumes that were adjusted by an outside client
between the read-only corpus and the audible baseline stayed fixed through every step;
no command in this run named a non-test zone.

A note for agents: `play-from-here` takes a **queue item id** from `roonctl queue`, not
a queue position. In the 0.6.1 run a small number such as `2` was not a queue item id on
this Core (real ids were six digits); Roon ignored it and the command still exited 0. As
of 0.6.2 the command checks the id against the zone's queue first, so that case exits 5
with the valid ids, `--position N` resolves the 1-based row, and the command verifies the
now-playing item after sending.

## 0.6.3 whole-queue validation (read-only)

Run on 2026-12-05 against `Core A`, `roonctl 0.6.3`, on a paused zone whose Core-reported
queue held 2,566 rows. Every step was `--dry-run`, which sends nothing. `--position 2400`
resolved to a real `queue_item_id` and `--position 2566` resolved to the last row;
`--position 2567` exited 5 (`queue_position_out_of_range`) with `queue_size: 2566`. Each
read took about 1.1 s. Zone state stayed paused; the config file's contents were
unchanged. The fake-Core suite covers the same paths without a Core.
