# Skill load proofs

`roonctl skill install` writes the file; this page records which harnesses then
loaded it with their own discovery code. Each proof installs the harness and the
skill under one temporary scratch directory, with no global install, no account or
credential, and no Roon Core connection.

Re-run every proof:

```sh
./scripts/prove-skill-loads.sh
```

The script prints one PASS/FAIL/NOT-RE-RUN line per harness and exits non-zero
only when a harness that could be installed failed. `--only name[,name]` runs a
subset, `--keep` keeps the scratch root and logs, and `--verbose` tails a failing
harness's log. It uses `scripts/skill_load_stub.py` for the pi/omp system-prompt
proofs: a standard-library OpenAI-compatible server that records the request and
returns a short completion, with a dummy key and no provider account.

Last full run: 2026-12-05 (the 0.6.1 release run), 122s wall time, six PASS, no failures.
Versions below are the ones that run actually installed, not the versions from the
earlier manual probing.

| Harness | Version | Proof command | Observed evidence |
| --- | --- | --- | --- |
| opencode | 1.19.6 | `XDG_CONFIG_HOME=<scratch>/h/opencode/.config opencode debug skill` | `debug skill: name=roonctl location=<scratch>/h/opencode/.config/opencode/skills/roonctl/SKILL.md` |
| oh-my-pi (`omp`) | 19.4.4 | `PI_CODING_AGENT_DIR=<scratch>/h/omp/piconfig omp skill list --json` | `skill list: name=roonctl source=native:user filePath=<scratch>/h/omp/piconfig/skills/roonctl/SKILL.md`; its system prompt also carried `- roonctl: Use when controlling Roon ...` |
| pi | 0.73.1 | `PI_CODING_AGENT_DIR=<scratch>/h/pi/piconfig pi --provider stub --model skill-load-proof -p --mode json --no-session --offline ...` | system prompt carried `<available_skills><skill><name>roonctl</name><description>Use when controlling Roon ...` |
| OpenClaw | 2026.12.2 | `OPENCLAW_STATE_DIR=<scratch>/h/openclaw/.openclaw openclaw skills list --json` | `skills list: name=roonctl source=openclaw-managed modelVisible=true eligible=true` |
| Grok Build | 1.0.104 | `GROK_HOME=<scratch>/h/grok/.grok grok inspect` | `Skills (1)` → `roonctl  user` |
| Goose | 1.61.1 | `HOME=<scratch>/h/goose goose skills list` | `skills list: row roonctl location=<scratch>/h/goose/.agents/skills/roonctl` |

NOT-RE-RUN: Grok Build 2.0.9. The pinned artifact
`https://x.ai/cli/grok-2.0.9-linux-x86_64` now returns HTTP 404
(`curl: (22) The requested URL returned error: 404`), and the stable channel
(`https://x.ai/cli/stable`) serves 1.0.104. The script tries 2.0.9 first and
records that 404, then installs the current stable 1.0.104, whose `grok inspect`
prints the same `Skills (1)` → `roonctl  user` row. Read the Grok row as a
1.0.104 proof, not as a re-run of 2.0.9.

Notes:

- `oh-my-pi` is the `@oh-my-pi/pi-coding-agent` package whose binary is `omp`; the
  unscoped `oh-my-pi` npm package is a Pi extension and its published bin does not
  start. `omp` needs `bun`; the script installs Bun from bun.sh into the scratch
  root.
- omp 19.4.4 does have `omp skill list --json` (the earlier page's claim that it
  had no list subcommand does not hold for this version). pi still has no
  list-skills command, so pi's proof is the model-visible system prompt; omp got
  both the list row and the system prompt.
- OpenClaw 2026.12.2 requires Node `>=24.16.0`; the machine's system Node is
  22.22.2, so the script installs Node 26.14.0 into the scratch root and runs
  OpenClaw with it.
- Grok Build's `grok inspect` lists skills without signing in; no login was
  added. The script does not run the Grok model (`grok -p`), so it does not prove
  provider access.
- Goose is the shared `~/.agents/skills` row; Codex and Gemini CLI point at the
  same row but are not re-run by this script.
- No Roon Core is contacted by this page's script: the only roonctl command is
  `roonctl skill install`, and `ROONCTL_CONFIG` and `ROONCTL_TOKENS` point inside
  the scratch root, so the real config and token are never read.

Path-only targets are the remainder: their path comes from the vendor's current
documentation, but the product was not installed here. `roonctl skill targets
--json` exposes `load_proven`, `confidence` and the docs URL for every row.
