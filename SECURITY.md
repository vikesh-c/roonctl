# Security policy

## What roonctl can do

roonctl controls playback and reads the library of a Roon Core. A pairing token grants
control of every zone the Core exposes and read access to everything browse returns. It
does not grant filesystem access, account access or the ability to install software on
the Core.

## How roonctl protects the token

- Tokens are stored in `$XDG_CONFIG_HOME/roonctl/tokens.json`, keyed by Core id, written
  atomically with mode 0600.
- The token is never printed by any command and never included in JSON output, error
  details, hints or verbose logs.
- roonctl sends a token only to the endpoint it has discovered or that you configured,
  and only once that endpoint reports the Core id the token belongs to. Roon's Extension
  API runs over a plaintext WebSocket (`ws://`) on the local network and has no
  certificate to pin, so any host that can answer discovery can claim a Core id. Run
  roonctl on a network you trust, reach the Core through a VPN, or pass `--host` to name
  the address directly.
- `roonctl status` reports only whether the token file exists and whether its mode is
  secure; it repairs a loose mode and says so.
- Config and tokens are separate files, so sharing a config does not share a credential.

If you believe a token has been exposed, revoke it in Roon (**Settings → Extensions →
roonctl → Remove**) and pair again. Deleting `tokens.json` also removes local copies.

## Reporting a vulnerability

Do not open a public issue for a security problem. Use GitHub's private vulnerability
reporting on the repository:
<https://github.com/vikesh-c/roonctl/security/advisories/new>. Include:

- the version (`roonctl --version`),
- the command and, if possible, the JSON error,
- what an attacker could do,
- whether a token or library data was exposed.

You will get an acknowledgement within a few days. Please allow a fix and a release
before publishing details.

## Scope

In scope:

- token disclosure through output, logs, errors or crash reports,
- authentication bypass or control of a Core without a token,
- injection through Roon-supplied strings (zone names, item titles, image keys),
- unsafe file writes outside the config directory.

Out of scope:

- attacks that require access to the machine's user account or root,
- Roon Core or Roon application vulnerabilities (report those to Roon),
- denial of service by a compromised Core,
- the documented limits of Roon's API (read-only queue, no profile switching).

## Handling untrusted input

Everything the Core sends is treated as data: zone and item names are never evaluated,
shell-expanded or used as paths. Image writes require an explicit `--out` path and are
written atomically; directory creation is limited to the path you name.
