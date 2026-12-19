# roonctl

[![PyPI](https://img.shields.io/pypi/v/roonctl.svg)](https://pypi.org/project/roonctl/)
[![Python versions](https://img.shields.io/pypi/pyversions/roonctl.svg)](https://pypi.org/project/roonctl/)
[![License: MIT](https://img.shields.io/pypi/l/roonctl.svg)](LICENSE)
[![CI](https://github.com/vikesh-c/roonctl/actions/workflows/ci.yml/badge.svg)](https://github.com/vikesh-c/roonctl/actions/workflows/ci.yml)

Control a Roon Core from the command line, or from an AI agent, without a daemon, a GUI,
or a vendor SDK. One WebSocket, one command, one answer.

```console
$ roonctl zones
ZONE              STATE     VOLUME  NOW PLAYING
Zone One          playing   42%     Track Title — Artist Name
Zone Two          stopped   —       —
```

**Unofficial.** Not affiliated with or endorsed by Roon Labs. Roon is a trademark of
Roon Labs. roonctl speaks Roon's documented Extension API and is not a Roon product.

## Why roonctl

- **Built for agents.** JSON whenever stdout is not a TTY, stable exit codes, a published
  error schema, `commands --json` and `schema` for introspection, `--dry-run` on every
  state-changing command, and name resolution that fails loudly instead of guessing. It
  ships a skill that installs into about thirty agent harnesses.
- **No daemon, no state.** Each invocation opens one connection, acts, verifies what it
  can, and exits. There is no background service to keep alive and nothing to restart
  after an upgrade.
- **Wide coverage.** Discovery, pairing, zones and outputs, transport, volume, mute and
  standby, grouping and transfer, queue reading and play-from-here, browse and search,
  filtered play-all, arbitrary item actions, album art, and a live NDJSON event stream.
- **Small and typed.** Two runtime dependencies (`click`, `websocket-client`), a typed
  client for Roon's documented Extension API, strict `mypy`, and a test suite that runs
  against a mock Core with no Roon required.
- **Honest about the API.** Where Roon's public API cannot do something, roonctl says so
  and exits with a stable code instead of reaching for unsupported protocols.

roonctl talks to Roon's official Extension API on `ws://<core>:9330/api`. It does not use
Roon's internal port-9332 protocol, which Roon does not support for third parties.

## Agent quick start

```console
roonctl discover            # find a Core on the LAN, or pass --host later
roonctl pair                # tap Enable in Roon > Settings > Extensions
roonctl commands --json     # every command, flag, example and exit code
roonctl zones --json        # one JSON document on stdout
roonctl skill install --target detected
```

Read [docs/agent-usage.md](docs/agent-usage.md) for the short contract, or
`roonctl skill show` for the same information packaged for an agent. Add `--compact`
for one-line JSON and `--terse` to drop null and empty fields.

## Requirements

- Python 3.11, 3.12 or 3.13
- Linux, macOS or Windows 10/11
- Roon 1.8 or newer (developed against Roon 2.x)
- Network access from the machine running roonctl to the Core's port 9330

## Platforms

roonctl runs on Linux, macOS and Windows. The full suite, lint, types and docs checks
run on every push for every combination below:

| OS | Python | Interface discovery |
| --- | --- | --- |
| Linux (`ubuntu-latest`) | 3.11, 3.12, 3.13 | `ioctl` interface table, `/proc/net/route` |
| macOS (`macos-latest`) | 3.11, 3.12, 3.13 | `ifconfig -a`, `route -n get default` |
| Windows (`windows-latest`) | 3.11, 3.12, 3.13 | PowerShell `Get-NetIPAddress` / `Get-NetRoute` |

The macOS and Windows jobs also run live checks against the runner's real network:
the interface enumerator must return loopback plus a real address with a real netmask,
and the default-route lookup must name an interface. No test needs a Roon Core.

Windows needs no extra runtime dependency: roonctl asks the built-in Windows
PowerShell 5.1 for one JSON report (addresses, adapter state, default route), parses
it, and falls back to the hostname probe if PowerShell is unavailable.

## Install

Cross-platform, from PyPI:

```console
uv tool install roonctl
# or
pipx install roonctl
```

From the repository (pin a release tag; `main` tracks unreleased code):

```console
uv tool install "git+https://github.com/vikesh-c/roonctl.git@v1.1.0"
```

Or run the installer, which uses `uv tool` and can also install the bundled agent
skill. `install.sh` is POSIX shell and supports **macOS and Linux only**; on Windows
use `uv tool install` or `pipx install` above:

```console
curl -fsSL https://raw.githubusercontent.com/vikesh-c/roonctl/main/install.sh | sh
```

By default the installer installs the latest release from PyPI. `--no-skill` skips the
bundled skill, and `--ref REF` installs a specific git tag or branch instead.

Check the install:

```console
roonctl --version
roonctl commands --json
```

## Quick start

1. Run any command. On the first run, roonctl sweeps every up interface (multicast,
   broadcast, a bounded unicast probe of the local /24s, and Tailscale peers if
   `tailscale` is installed), uses the only Core it finds, and remembers it by its
   stable unique id:

   ```console
   roonctl discover
   ```

   If the Core is on a network with no route from this machine, or several Cores answer,
   pass the host or save one explicitly:

   ```console
   roonctl config core add main --host 192.0.2.10
   roonctl config core use main
   ```

2. Pair. This opens a connection and waits while you approve the extension:

   ```console
   roonctl pair
   ```

   In Roon: **Settings → Extensions → roonctl → Enable**. The token is stored with mode
   0600 next to the config file and is never printed.

3. Use it:

   ```console
   roonctl zones
   roonctl now --zone "Zone One"
   roonctl volume --zone "Zone One" --set 30
   roonctl play --zone "Zone One" --search "album title"
   roonctl play-all --zone "Zone One" TIDAL "Your Favorites" Tracks --match-subtitle "Artist Name" --shuffle
   roonctl pause --zone "Zone One"
   ```

   `--search` drills from the best hit (or from `--type album|artist|track|playlist`)
   into the item's action list, then runs the action in the same Core connection.

## Troubleshooting the first connection

- **No Core found.** Discovery uses UDP 9003 and the client connects on TCP 9330.
  Check that this machine and the Core are on the same network (same VLAN, no
  guest-Wi-Fi or client isolation), that the local firewall allows both ports, and
  that Docker, WSL or a virtual machine is not putting the LAN behind NAT. If the Core
  is reachable but discovery misses it, name it by address and pair with it:

  ```console
  roonctl config core add main --host 192.0.2.10
  roonctl pair --core main
  ```

  You can also pass `--host 192.0.2.10` to a command instead of saving a named Core.

- **roonctl is not listed in Roon's Settings → Extensions.** The entry appears while
  `roonctl pair` is waiting for approval. Run `roonctl pair` again and watch the screen
  while it waits.

- **The pairing window closed.** `pair` waits two minutes for the Enable tap. Run
  `roonctl pair` again, or give it longer with `roonctl pair --wait 300` (the maximum is
  600 seconds).

- **`auth_required` or "not paired".** The Core is reachable but this machine has no
  token for it: run `roonctl pair` and tap Enable. `roonctl status` reports whether the
  current Core is authorized.

- **Remove or re-pair.** In Roon, open **Settings → Extensions → roonctl → Remove** to
  remove the authorization. If the entry does not come back, reopen the Roon app, then
  run `roonctl pair` and tap Enable again. The token file is updated in place.

## Commands

Run `roonctl commands --json` for the machine-readable tree, or
`roonctl <command> --help` for options. The full reference is in
[docs/commands.md](docs/commands.md).

| Area | Commands |
| --- | --- |
| Setup | `discover`, `pair`, `status`, `config` (`show`, `path`, `init`, `core`, `profile`) |
| Discovery | every up interface, per-interface broadcast, a bounded unicast sweep, TCP 9330 registry fallback, Tailscale peers; one Core is used automatically, several are listed |
| Read | `zones`, `outputs`, `now`, `queue`, `browse`, `search`, `albums`, `artists`, `tracks`, `genres`, `composers`, `playlists`, `internet-radio` |
| Transport | `play`, `play-radio`, `play-all`, `resume`, `pause`, `playpause`, `stop`, `next`, `previous`, `seek`, `shuffle`, `loop`, `auto-radio`, `pause-all` |
| Volume | `volume` (`--set`, `--by`, `--step`, `--raw`), `mute` (`on`, `off`, `toggle`, `--all`) |
| Zones | `group`, `ungroup`, `transfer`, `standby`, `toggle-standby`, `convenience-switch` |
| Queue | `queue`, `play-from-here` |
| Media | `art`, `image` (both support `--original`) |
| Live | `watch` |
| Items | `action` (run any named browse action on an item) |
| Discover | `stats`, `radio-now` |
| Agent | `commands`, `schema`, `skill` (`show`, `path`, `targets`, `install`) |

Every state-changing command supports `--dry-run`, which prints the exact request it
would send and exits without changing the Core. It still connects, so an unreachable
Core fails with exit 3 rather than pretending the plan would have worked.

### Examples

```console
# What is playing everywhere?
roonctl zones --json

# Check what a play would do before it replaces the queue
roonctl --dry-run play --zone "Zone One" Library Albums "Album Title"

# Play the best search hit
roonctl play --zone "Zone One" --search "album title" --type album

# Queue a filtered set without touching the current queue
roonctl play-all --zone "Zone One" Library Albums --match-field subtitle --match "Artist Name" --action queue

# Library counts, top artists and genres (Roon API only)
roonctl stats --top 5

# Start Roon Radio from the library track playing now (replaces the queue)
roonctl radio-now --zone "Zone One" --dry-run

# Stream events as NDJSON
roonctl watch --zone "Zone One" --duration 60 --json

# Save album art next to a report
roonctl art --zone "Zone One" --out cover.jpg
```

## Configuration

Precedence, highest first: command-line flags, environment variables, the selected
profile, the config file.

roonctl uses the same `~/.config/roonctl` directory on every OS, so one config format
and one set of instructions work everywhere:

| OS | Default directory |
| --- | --- |
| Linux, macOS | `$XDG_CONFIG_HOME/roonctl`, else `~/.config/roonctl` |
| Windows | `%XDG_CONFIG_HOME%\roonctl` when set, else `%USERPROFILE%\.config\roonctl` |

| Path | Purpose |
| --- | --- |
| `.../roonctl/config.toml` | Cores, profiles, timeout |
| `.../roonctl/tokens.json` | Pairing tokens, protected per OS (below) |

Token protection is per OS. On Linux and macOS `tokens.json` is created `0600` and
`status` repairs a group- or world-readable file back to `0600`. Windows has no mode
bits: `os.chmod` only toggles the read-only attribute, so roonctl relies on the ACL
that `%USERPROFILE%` inherits (the signed-in user, SYSTEM and Administrators). On
Windows `status` reports `"secure": true, "mode": null` instead of pretending a
`chmod` tightened an ACL. Keep the file inside your user profile.

Environment variables: `ROONCTL_CONFIG`, `ROONCTL_TOKENS`, `ROONCTL_CORE`,
`ROONCTL_HOST`, `ROONCTL_PORT`, `ROONCTL_ZONE`, `ROONCTL_TIMEOUT`, `ROONCTL_JSON`.

```toml
default_core = "main"
default_profile = "evening"
timeout = 10.0

[core.main]
host = "192.0.2.10"
port = 9330

[profile.evening]
core = "main"
zone = "Zone One"
volume_step = 2
```

Profiles are named defaults, not separate Cores: `roonctl --profile evening zones`
uses the evening zone when `--zone` is omitted.

## Agent usage

JSON is the default whenever stdout is not a TTY, and `--json` forces it. `--human`
forces the table view.

```console
$ roonctl commands --json
$ roonctl schema zone_list
$ roonctl zones --json
$ roonctl --dry-run play --zone "Zone One" --item-key 1234
$ roonctl watch --zone "Zone One" --duration 60 --json
```

Rules the CLI keeps so an agent can rely on it:

- **One JSON document per invocation on stdout.** Progress and warnings go to stderr.
  `watch` is the exception: one JSON object per line on stdout, as documented.
- **No prompts.** Commands either work or fail; `pair` waits for a human tap in Roon,
  which is the only human step.
- **Stable exit codes.** See the table below. The same codes appear in
  `commands --json`.
- **One error shape** on stderr:

  ```json
  {"error": {"code": "zone_not_found", "message": "...", "exit_code": 5, "hint": "...", "details": {}}}
  ```

- **No silent guesses.** A zone name that matches two zones exits 6 with the candidate
  list; pass a full name or a `zone_id`.
- **Connect, act, exit.** Each command opens one connection and closes it. There is no
  background process to keep alive. `watch` is the deliberate exception.

| Exit | Name | Meaning |
| --- | --- | --- |
| 0 | `ok` | Success |
| 1 | `error` | Unexpected failure |
| 2 | `usage` | Bad arguments or configuration |
| 3 | `connect` | Core unreachable |
| 4 | `auth` | Pairing required or refused |
| 5 | `not_found` | Zone, output, item, Core or schema does not exist |
| 6 | `ambiguous` | More than one object matched |
| 7 | `unsupported` | The Core or endpoint cannot do this |
| 8 | `timeout` | The Core did not reply in time |
| 9 | `refused` | The Core understood but declined |
| 10 | `protocol` | The Core sent an unexpected message |

The bundled skill teaches an agent the same contract. `roonctl skill show` prints the
quick start; `roonctl skill show --reference` prints the full manual, and installing the
skill writes both `SKILL.md` and `reference.md` beside it. Install it for one agent, every
agent detected on this machine, or every supported agent (about thirty, from Hermes and
Claude Code to OpenClaw, Grok Build, Antigravity, opencode, pi and oh-my-pi):

```console
roonctl skill install --target hermes
roonctl skill install --target detected
roonctl skill install --target all --dry-run
roonctl skill targets
```

Installing proves the file landed; loading it is the agent's job. Ten rows are
load-proven: Hermes, Codex, Gemini CLI, opencode, oh-my-pi, pi, OpenClaw, Grok Build,
Goose, and the shared `~/.agents/skills` path. Each was listed by that agent's own
discovery code, using a temporary install and no new login; the commands and output
are in [docs/skill-load-proof.md](docs/skill-load-proof.md). `skill targets --json`
marks those rows `load_proven`. Every other target is path-only: the path comes from
that vendor's current docs, but the product was not installed here to load it.
`skill targets` prints the confidence and the docs URL for every row.

## Stability

roonctl follows [semantic versioning](https://semver.org/). **From 1.0, these are the
stable interfaces**, and a change to any of them needs a major version:

- **Command names and paths** in `roonctl commands --json`.
- **Flags and parameters** for those commands, including `--dry-run` and `--json`.
- **JSON output schemas** published by `roonctl schema <name>`, including the error
  object. New optional fields are additive and may appear in a minor release; existing
  fields keep their name, type and meaning.
- **Exit codes** and the `error.code` values listed in `commands --json`.

Human-readable tables are not a stable interface: use `--json`. The bundled skill's
content may improve in a minor release; its command contract follows the rules above.

## Safety

- The pairing token grants control of every zone and read access to the library. It is
  written separately from config, never printed, and never included in error details or
  logs: `0600` on Linux and macOS, and inside the per-user profile's inherited ACL on
  Windows.
- No control path retries. A retried "next track" is a double skip; a retried "play" can
  restart playback. If a reply is lost, the command fails and you decide.
- `browse` never runs an item's action. `browse --item-key` requires `--item-hint`
  from the item's own output: `list` and `action_list` are accepted, and
  `--item-hint action` is refused with a pointer to `play` and `action`. Under
  `--dry-run`, `--item-key` prints the selection it would make and sends no browse
  request.
- `play` with Play Now (and Play Album / Play Artist) **replaces the zone's current
  queue**, and `transfer` replaces the destination queue. Roon's API has no queue
  restore, so use `action --action Queue` or `Add Next` when you mean to add rather than
  replace.
- Tests use a mock Core on loopback. Nothing in the default gate touches a real Core or
  your library.

## Roon API limits

These are limits of Roon's public API, not of roonctl. They are reported honestly and
not worked around with unsupported protocols.

- The play queue is **read-only**: no remove-from-queue, no clear-queue, no reorder.
  `play-from-here` is supported, but Roon does not acknowledge it: the Core sends no
  reply and still jumps the queue. roonctl validates the id against the zone's queue
  before sending (`--position N` resolves a 1-based position), then verifies the
  now-playing item and fails with exit 9 if the zone did not move.
- There is **no liked/favourite flag** in the API and no library add/like method.
  TIDAL "Your Favorites" is the streaming service's liked list; filter it with
  `--match-title`/`--match-subtitle` to act on "my liked X".
- **Radio cannot start from the now-playing object**: the transport API has no radio
  method and `now_playing` is text-only. `play-radio` uses the `Start Radio` action on a
  resolved browse item, which is the only radio primitive the API offers; `radio-now`
  finds the playing track in the library by title and lead artist first and refuses
  when it cannot pick exactly one.
- The API does not expose the signal path (bit depth, sample rate, DSP), lyrics, Focus
  filters, or browse-side sort/filter. roonctl filters locally after reading a level.
- Roon **profiles cannot be switched** through the API. roonctl profiles are CLI
  defaults, not Roon listening profiles.
- Some smart playlists and streaming-service folders do not expose browsable items.
  `browse` and `search` show exactly what the Core returns.
- `internet-radio` reads the Core's `My Live Radio` tree. A library with no saved
  stations returns one `No Results` placeholder row; that is an empty library, not a
  browse failure.
- Extension registration requires the one-time **Enable** tap in Roon. There is no
  headless pairing.
- Image fetch returns the bytes the Core provides; roonctl does not upscale or cache.
- There are **no play counts, years or file formats** in the API. `stats` counts what the
  browse hierarchies list and says what it cannot.

## Development

```console
git clone https://github.com/vikesh-c/roonctl.git
cd roonctl
uv sync --locked --extra dev
./scripts/check.sh
```

`scripts/check.sh` is the gate: `uv sync --locked`, `ruff check`, `ruff format --check`,
strict `mypy`, the generated command docs check, and `pytest` with branch coverage
(minimum 90%, read from `pyproject.toml`). The tests start a fake Roon Core on
loopback that speaks the real WebSocket and MOO/1 framing, so they need no Roon.

`docs/live-test-matrix.md` records the real-Core checks with pass / dry-run-only /
API-limit status and the reason for each. `docs/api-coverage.md` maps every public Roon
API method to its command and lists the gaps no client can close.

Live tests are opt-in: `ROONCTL_LIVE_HOST=<host> pytest -m live`. They are short and
quiet, record what they change, and restore it.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and
[CONTRIBUTING.md](CONTRIBUTING.md) for the workflow.

## License

MIT. See [LICENSE](LICENSE).

Roon is a trademark of Roon Labs. roonctl is an unofficial community project, not
affiliated with or endorsed by Roon Labs.
