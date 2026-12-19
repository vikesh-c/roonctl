# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [1.1.0] - 2026-12-18

### Added

- `roonctl stats`: library counts (tracks, albums, artists, composers, genres, playlists),
  the artists you own the most tracks and albums of, and the genre breakdown, read through
  Roon's browse API from any machine that reaches the Core. It lists what the API cannot
  give (plays, years, formats) instead of guessing.
- `roonctl radio-now --zone Z`: start Roon Radio from the library track the zone is playing.
  The track is found in the library by its title (ignoring case, punctuation and remaster
  labels, but not `(With You)`-style subtitles) and its lead artist: a streamed song that only
  credits the artist as a writer does not match. The command refuses, rather than guesses,
  when the track is not there or two different tracks fit, and warns when identical rows
  mean the first was used. It replaces the queue; `--dry-run` shows the plan.

### Notes

- Every 1.0 command, flag, JSON field and exit code is unchanged.
- `roonctl` talks only to your Roon Core.
- 966 tests.

## [1.0.7] - 2026-12-18

### Fixed

- `play-all` of a list of thousands of items no longer floods the Core: queue
  additions go out in paced bursts of 10 with a half-second pause between bursts
  (about 20 items per second) instead of as fast as the socket allows. The
  unpaced burst stalled the Core for seconds, dropped Cast endpoints and left
  the zone stopped. A run within a single burst is not paused.
- `play-all` verification no longer fails forever when the Core trims its own
  oversized queue while items are added quickly. A plan above 100 items
  tolerates the Core's own trimming, up to 2% of the plan and at most 50 rows,
  and reports what the Core kept as a warning instead of exiting with
  `action_not_verified`. Plans of 100 items or fewer keep the strict 1.0.3
  count.
- A `play-now-then-queue` run now fails verification when the zone ends stopped
  or paused, even when it still shows the planned track: a stopped zone is not
  a verified play, and the command says so.

### Added

- `play-all` refuses a selection above 5,000 items before sending any action.
  Roon's queue holds 8,000 items; the error names the selection size and hints
  at `--limit` or narrower filters.

### Notes

- 850 tests. Regression coverage for all of the above runs on the fake Core,
  including a Core that trims a large queue the way Roon's own maintenance
  does.

## [1.0.6] - 2026-12-17

### Changed

- Connections now shut the socket down at once on exit instead of sending a close
  frame and waiting for the reply the Roon Core never sends. Every online command
  waited about 700 ms per connection, and `status` paid it twice. Measured on macOS
  (Apple silicon): `zones --json` falls from 763 ms to 66 ms and `status --json`
  from 1,468 ms to 59 ms; `browse`, `now`, `queue` and the library lists fall 9-11x;
  search-based commands fall 2-3x because the Core's own search takes most of the
  time.
- `--compact` prints JSON on one line and `--terse` drops null and empty fields. Keys
  an agent acts on (`item_key`, `zone_id`, `three_line`, `hint`, `error.code`) are
  always kept. The default output is unchanged.
- The bundled skill is a 4.5 KB quick start plus a separate `REFERENCE.md` with the
  full manual (`roonctl skill show --reference`). `skill install` writes both files
  beside the agent's `SKILL.md`; every safety and ambiguity rule is kept.
- The skill now prefers a browse path when the album, playlist, artist or track is
  already known, and keeps `--search` for discovery. A path dry run takes about 100 ms
  against 550 ms for the same resolution through search.
- Commands load only the modules they need: `import roonctl.cli` falls from 56 ms to
  34 ms and offline commands such as `config path` from 50 ms to 30 ms. `commands`
  and `schema` output is unchanged.

### Notes

- 840 tests. Shorter test windows take the serial suite from 70 s to 41 s and the
  full gate from 15 s to 10 s; the gate passes on Python 3.11, 3.12 and 3.13 from the
  committed `uv.lock`.

## [1.0.5] - 2026-12-12

### Fixed

- `play-all --action` now accepts the documented hyphenated modes
  (`play-now-then-queue`, `queue`, `add-next`). The spaced spelling (`add next`) still
  works as an alias, so commands written for 1.0.4 keep running. The help and the
  usage error list the same three modes the JSON output reports, so the command and
  the bundled skill no longer disagree.

### Notes

- 819 tests, and the gate passes on Python 3.11, 3.12 and 3.13 from the committed
  `uv.lock`.

## [1.0.4] - 2026-12-07

### Fixed

- `play-all` on an album or a playlist now queues the tracks instead of opening the
  level's own `Play Album` rows, and `--limit` is applied to the tracks it can actually
  play. A level whose rows are all shortcuts to other levels fails with
  `not_playable` and names them, rather than reporting a first item that is not a track.
- `play`, `play-radio`, `action` and `play-all` compare the zone's title against a
  browse row with the track number removed ("1. Rehab" in the list, "Rehab" in the
  zone), so an album played by path no longer fails its own verification.
- `play`, `play-radio` and `action` now read the zone back after a path or `--item-key`
  play and fail with `action_not_verified` instead of reporting `executed: true` when
  the Core accepted the command and nothing changed.
- `image` and `art` report the image type the Core actually sent and warn when it is
  not the one requested, so a PNG request answered with a JPEG is visible instead of
  being written to a `.png` file silently.
- `image` with an unknown or expired `--key` now fails with `image_unavailable`, a
  timeout exit code and a hint naming the key, instead of blaming the Core for a
  timeout with no context.
- `seek` refuses a target outside the current track before sending it, naming the
  track length, instead of leaving the zone stopped with a silent failure.
- `loop next` resolves the mode Roon advances to and verifies the zone reached it.
  Roon reports only `disabled`, `loop` and `loop_one`; its `next` means "advance one
  mode", not "set the mode to next".
- `play-from-here` no longer says "not both" when neither a queue item nor a position
  was given; the two mistakes now have their own message and hint.
- A Core that answers a browse request with `InvalidItemKey` now gets an error saying
  the key belonged to the browse session that produced it, and `play --dry-run` with
  an action `--item-key` says a dry run cannot check it.
- A title that matches more than one row with `--index` now gets the hint that names
  `--match-title`/`--match-subtitle`, instead of a hint about descending into a leaf.
- `pause-all --dry-run` lists the zones it would pause instead of an empty target, and
  says that `--zone` does not narrow an all-zone pause.
- `pair --dry-run` resolves a Core through discovery without writing `config.toml` or
  a token file, so a preview leaves the machine as it found it.

### Changed

- A command whose registration is closed by a newer registration retries the
  handshake instead of exiting 3. Roon allows one registration per extension id, so
  the older process was losing the race and reporting a connection failure.
- The `action_result` schema requires `dry_run` only and documents every field both
  the transport commands and item actions emit, so `play --json` and `action --json`
  validate against it.
- The bundled skill's Settings example lists what 2.75 actually has (`Profile`,
  `Display Settings`) and points a library search at `roonctl search`; `browse
  --input` is described as feeding an `input_prompt` row when the level has one.

### Notes

- 815 tests, and the gate passes on Python 3.11, 3.12 and 3.13 from the committed
  `uv.lock`.

## [1.0.3] - 2026-12-07

### Fixed

- `play-all` now waits for its first Play Now to be visible before it queues the
  rest, so the Play Now's queue replacement cannot land after the Queue appends and
  wipe them. If the first play never shows, the command fails without queueing.

### Added

- `play`, `play-radio`, `action`, `play-all` and the browse commands report a
  `warnings` entry naming any `--match*` or `--exclude*` filter that matched no item,
  so a mistyped exclude cannot silently let the row through.
- The bundled skill says that `--regex` applies to every filter in the command, so a
  literal title containing regex punctuation must be escaped or the option left off.

### Notes

- 778 tests, and the gate passes on Python 3.11, 3.12 and 3.13 from the committed
  `uv.lock`.

## [1.0.2] - 2026-12-06

### Changed

- The installer installs the latest release from PyPI by default, so a later install
  stays current without editing the script. `--ref REF` still installs a specific tag
  or branch, and the README's curl command now uses the stable `main` path.
- `roonctl --help` starts with `discover`, `pair` and `zones`; `config core add --host`
  is shown as the fallback for a Core that discovery cannot find, or when several Cores
  answer.
- A pairing timeout now says how long it waited, and tells you to run `roonctl pair`
  again or to allow more time with `--wait`.

### Added

- A "Troubleshooting the first connection" section in the README covering a Core that
  discovery cannot find (network, firewall, Docker/WSL/VM NAT), the Extensions entry,
  the two-minute pairing window, and removing or re-pairing the extension.
- The test suite fails when the installer or README pins a release tag other than
  `__version__`, so an install instruction cannot go stale unnoticed.

### Notes

- 765 tests, and the gate passes on Python 3.11, 3.12 and 3.13 from the committed
  `uv.lock`.

## [1.0.1] - 2026-12-06

### Fixed

- `browse` no longer runs an item's action. Selecting with `--item-key` requires the
  item's own `--item-hint`: `list` and `action_list` navigate, and `action` is refused
  with a pointer to `play` and `action`. `--dry-run` with `--item-key` prints the
  selection it would make and sends no browse request.
- `volume --by` and `volume --set` report the percent the output will actually reach
  after the Core snaps the value to its native step, instead of the unsnapped request.
- `play` chooses only an action titled Play Now, Play Album, Play Artist, Play Track or
  Play Playlist. A level that offers only Queue or Start Radio is refused with
  `not_playable` and the actions it does offer, instead of running the first one.
- `watch` exits with code 10 and an error object when a subscription handler fails,
  instead of losing updates and exiting as if the stream were healthy.
- A level or queue row is verified by its whole title, so a different track whose title
  contains the planned one no longer counts as proof.
- Image output is written to a temporary file and renamed into place, so a failed or
  interrupted write cannot truncate an existing file.
- A MOO frame whose body length differs from `Content-Length` is rejected as a protocol
  error instead of being silently trimmed.

### Changed

- Image output is written owner-only (0600), like the config and token files.
- `art` and `image` accept `--image-format`, matching the JSON field and the Roon API;
  `--format` remains as an alias.
- The project version is declared once, in `src/roonctl/__init__.py`. The installed
  package metadata, `roonctl --version` and the bundled skill stamp are checked against
  it.

### Security

- `SECURITY.md` states the real trust model: Roon's Extension API runs over a plaintext
  `ws://` WebSocket on the local network, so the token is sent to the endpoint that
  reports the expected Core id, with no certificate to pin. The policy describes the
  exposure that trust model implies and how to reduce it.

### Notes

- 761 tests, 95% branch coverage, gate green on Python 3.11, 3.12 and 3.13 from the
  committed `uv.lock`.

## [1.0.0] - 2026-12-05

The first stable release. roonctl is an unofficial command-line client for Roon's
official Extension API: it finds a Core, pairs once, and then controls zones and reads
the library from a shell or from an AI agent. No daemon, no GUI, no vendor SDK.

### Added

- **Three operating systems.** Linux, macOS and native Windows 10/11 are tested in CI
  on Python 3.11, 3.12 and 3.13. macOS reads `ifconfig -a` and `route -n get default`;
  Windows asks the built-in PowerShell for one JSON report of addresses, adapter state
  and the default route, so real netmasks and per-interface broadcast work there
  without a new runtime dependency. Discovery also survives the ICMP port-unreachable
  that Windows reports as `WSAECONNRESET`, so a unicast sweep to an empty host cannot
  end the listen early, and a pending reset cannot swallow the next query. `install.sh`
  stays macOS/Linux; `uv tool install`
  and `pipx install` are the cross-platform installs.
- **Discovery and pairing.** SOOD discovery on every up interface (multicast, per-
  interface broadcast, a bounded unicast sweep of the local /24s, a TCP 9330 registry
  check, and Tailscale peers when available). One Core is used automatically, several
  are listed, and a discovered Core is remembered by its stable unique id. `pair`
  registers the extension and stores one token per Core at mode 0600, never printed.
- **Zones, outputs and transport.** `zones`, `outputs`, `now`, `play`, `play-radio`,
  `resume`, `pause`, `playpause`, `stop`, `next`, `previous`, `seek`, `shuffle`,
  `loop`, `auto-radio` and `pause-all`, with name resolution that fails loudly on
  ambiguity instead of guessing.
- **Volume and room control.** Absolute, relative, native-step and raw volume; mute per
  output; standby, toggle-standby, convenience-switch; grouping, ungrouping and
  transfer between zones.
- **Queue.** Reading with paging, and `play-from-here` by real queue item id or 1-based
  `--position`, validated against the whole queue and verified after sending.
- **Browse and search.** `browse`, `search` and the library shortcuts (`albums`,
  `artists`, `tracks`, `genres`, `composers`, `playlists`, `internet-radio`), field
  filters, regular expressions, `--index`, and `play-all` to play or queue a filtered
  set. `action` runs any named browse action on an item.
- **Media and live events.** Album art and image fetch at a chosen size or original
  resolution, and `watch`: an NDJSON event stream with keepalive, bounded reconnect and
  a clean `end` event.
- **An agent contract.** JSON on stdout whenever stdout is not a TTY, one JSON document
  per invocation, a single documented error object, stable exit codes, `commands --json`
  and `schema <name>` for introspection, and `--dry-run` on every state-changing
  command.
- **A bundled skill.** `roonctl skill show`, `path`, `targets` and `install` cover about
  thirty agent harnesses; ten are load-proven with each agent's own discovery code.
- **Stability policy.** From 1.0, command names, flags, JSON schemas and exit codes are
  stable; breaking any of them needs a major version.

### Security

- Pairing tokens live in a separate file, written atomically with mode 0600, and never
  appear in output, errors or logs.
- Discovery trusts the UDP source address, not a reply's self-declared `_replyaddr`. A
  configured Core that appears at a new address must prove the same core id over TCP
  before the address changes, and a stored token is never sent to a host that reports a
  different id.
- Human-readable output replaces terminal control characters, so a Core name or a track
  tag cannot retitle the window, clear the screen or set the clipboard.
- The installer pins the release tag `v1.0.0` by default, and the release workflow
  refuses a tag that does not match the declared version or is not on `main`.
- The Roon extension registration carries no email address: the Core's required `email`
  field is sent as an empty string, and the contact points at the repository.
- CI runs CodeQL, gitleaks over the full history, `pip-audit` against the lock, and
  dependency review on pull requests. Releases publish to PyPI through Trusted
  Publishing (OIDC) from a protected `pypi` environment, with no stored token.

### Notes

- 740 tests, 95% branch coverage, gate green on Python 3.11, 3.12 and 3.13 from the
  committed `uv.lock`.
- MIT licensed. Unofficial; not affiliated with or endorsed by Roon Labs. Roon is a
  trademark of Roon Labs.
