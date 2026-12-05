# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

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
  refuses a tag that does not match `pyproject.toml` or is not on `main`.
- The Roon extension registration carries no email address: the Core's required `email`
  field is sent as an empty string, and the contact points at the repository.
- CI runs CodeQL, gitleaks over the full history, `pip-audit` against the lock, and
  dependency review on pull requests. Releases publish to PyPI through Trusted
  Publishing (OIDC) from a protected `pypi` environment, with no stored token.

### Notes

- 740 tests, 96% branch coverage, gate green on Python 3.11, 3.12 and 3.13 from the
  committed `uv.lock`.
- MIT licensed. Unofficial; not affiliated with or endorsed by Roon Labs. Roon is a
  trademark of Roon Labs.
