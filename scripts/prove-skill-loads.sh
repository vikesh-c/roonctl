#!/usr/bin/env bash
# Re-runnable proof that each harness's own loader sees the roonctl skill.
#
# Every harness is installed under one mktemp scratch root, the skill is written
# by `roonctl skill install`, and the harness's own discovery command (or a local
# OpenAI-compatible stub for harnesses with no list command) is captured. No
# global install, no login, no real model provider, and no Roon Core connection:
# roonctl's config and token paths are redirected into the scratch root.
#
# Usage:
#   scripts/prove-skill-loads.sh [--keep] [--only name[,name...]] [--verbose]
#
# Exit status: 0 when every harness that could be installed passed. NOT-RE-RUN is
# not a failure; FAIL is. Scratch is removed on exit unless --keep is given.

set -u -o pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
ROONCTL="$REPO/.venv/bin/roonctl"
PY="$REPO/.venv/bin/python"
ORIG_HOME=${HOME:-}
[ -x "$ROONCTL" ] || { echo "missing $ROONCTL" >&2; exit 2; }
[ -x "$PY" ] || PY=$(command -v python3) || { echo "python3 not found" >&2; exit 2; }

KEEP=0
VERBOSE=0
ONLY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --keep) KEEP=1 ;;
        --verbose) VERBOSE=1 ;;
        --only) shift; ONLY=${1:-} ;;
        --only=*) ONLY=${1#--only=} ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/roonctl-skill-proof.XXXXXX") || exit 2
# Keep every install, cache and harness state under the scratch root. The
# original home is only remembered to keep the run directory out of its
# ancestor .agents/skills scan.
export HOME="$SCRATCH/home"
mkdir -p "$HOME"
# A scratch npm cache keeps the proof reproducible from the registry instead of
# silently reusing a tarball left by an earlier run.
export npm_config_cache="$SCRATCH/npm-cache"
NPM="$SCRATCH/npm"
INST="$SCRATCH/installers"
OUTDIR="$SCRATCH/out"
LOGDIR="$SCRATCH/logs"
RESULTS="$SCRATCH/results.tsv"
# Run harness commands from a directory outside $HOME when possible: pi and omp
# walk ancestor folders for .agents/skills, so a cwd under the user's home would
# pick up the real ~/.agents/skills in addition to the scratch install.
RUN=$(mktemp -d "${TMPDIR:-/tmp}/roonctl-skill-run.XXXXXX") || RUN="$SCRATCH/run"
case "$RUN" in
    "$ORIG_HOME"/*)
        rm -rf "$RUN"
        RUN=$(mktemp -d /tmp/roonctl-skill-run.XXXXXX) || RUN="$SCRATCH/run"
        ;;
esac
mkdir -p "$NPM" "$INST" "$OUTDIR" "$LOGDIR" "$RUN"
: > "$RESULTS"
START_TS=$(date +%s)
STUB_PID=""
FAILS=0

cleanup() {
    if [ -n "$STUB_PID" ]; then
        kill "$STUB_PID" 2>/dev/null || true
        wait "$STUB_PID" 2>/dev/null || true
    fi
    if [ "$KEEP" -eq 1 ]; then
        printf '\nscratch kept: %s\nrun dir kept: %s\n' "$SCRATCH" "$RUN"
    else
        rm -rf "$SCRATCH" "$RUN"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Keep roonctl away from the real config and token: skill install must never be
# able to reach the real Core, and the night lock forbids any zone command.
mkdir -p "$SCRATCH/roonctl"
export ROONCTL_CONFIG="$SCRATCH/roonctl/config.json"
export ROONCTL_TOKENS="$SCRATCH/roonctl/tokens.json"

info() { printf '==> %s\n' "$*"; }
warn() { printf '!!! %s\n' "$*" >&2; }

should_run() {
    [ -z "$ONLY" ] && return 0
    case ",$ONLY," in *",$1,"*) return 0 ;; esac
    return 1
}

begin() {
    NAME=$1
    LOG="$LOGDIR/$NAME.log"
    : > "$LOG"
    STATUS=""
    VERSION="unknown"
    EVIDENCE=""
    REASON=""
}

pass() { STATUS=PASS; EVIDENCE=$1; }

fail() {
    STATUS=FAIL
    REASON=$1
    warn "$NAME FAIL: $1"
    [ "$VERBOSE" -eq 1 ] && tail -n 12 "$LOG" >&2 || true
}

notrun() {
    STATUS=NOT-RE-RUN
    REASON=$1
    info "$NAME NOT-RE-RUN: $1"
}

finish() {
    [ -n "$STATUS" ] || { fail "internal: no status recorded"; }
    printf '%s\t%s\t%s\t%s\t%s\n' "$NAME" "$STATUS" "$VERSION" "$EVIDENCE" "$REASON" >> "$RESULTS"
    printf '    %-4s %s %s\n' "$STATUS" "$NAME" "$VERSION"
}

npm_install() {
    local dir=$1 pkg=$2
    npm install --prefix "$NPM/$dir" --no-fund --no-audit --loglevel=error "$pkg" >> "$LOG" 2>&1
}

npm_pkg_missing() {
    grep -qiE 'E404|ETARGET|No matching version|notarget|404 Not Found' "$LOG"
}

write_models_json() {
    local cfg=$1
    mkdir -p "$cfg"
    cat > "$cfg/models.json" <<EOF
{
  "providers": {
    "stub": {
      "baseUrl": "http://127.0.0.1:$STUB_PORT/v1",
      "api": "openai-completions",
      "apiKey": "dummy-key",
      "compat": {
        "supportsDeveloperRole": false,
        "supportsReasoningEffort": false
      },
      "models": [
        {
          "id": "skill-load-proof",
          "name": "skill-load-proof",
          "reasoning": false,
          "input": ["text"],
          "contextWindow": 128000,
          "maxTokens": 4096
        }
      ]
    }
  }
}
EOF
}

ensure_stub() {
    [ -n "$STUB_PID" ] && return 0
    mkdir -p "$SCRATCH/stub"
    STUB_RECORD="$SCRATCH/stub/requests.jsonl"
    STUB_PORT_FILE="$SCRATCH/stub/port"
    : > "$STUB_RECORD"
    rm -f "$STUB_PORT_FILE"
    "$PY" "$REPO/scripts/skill_load_stub.py" \
        --record "$STUB_RECORD" --port-file "$STUB_PORT_FILE" \
        > "$SCRATCH/stub/server.log" 2>&1 &
    STUB_PID=$!
    local i
    for i in $(seq 1 100); do
        [ -s "$STUB_PORT_FILE" ] && break
        sleep 0.1
    done
    if [ ! -s "$STUB_PORT_FILE" ]; then
        STUB_PID=""
        return 1
    fi
    STUB_PORT=$(tr -d '[:space:]' < "$STUB_PORT_FILE")
    return 0
}

stub_offset() {
    wc -l < "$STUB_RECORD" 2>/dev/null | tr -d '[:space:]'
}

stub_slice() {
    local offset=$1 dest=$2
    tail -n +"$((offset + 1))" "$STUB_RECORD" > "$dest"
}

check() {
    "$PY" "$SCRATCH/check.py" "$@"
}

# --- check.py ---------------------------------------------------------------
cat > "$SCRATCH/check.py" <<'PY'
import json
import re
import sys


def fail(msg):
    print(msg)
    raise SystemExit(1)


def read(path, mode="r"):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read() if mode == "r" else json.load(fh)
    except OSError as exc:
        fail(f"cannot read {path}: {exc}")
    except json.JSONDecodeError as exc:
        fail(f"{path} is not valid JSON: {exc}")


def content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return ""


def one_line(text, limit=500):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


mode = sys.argv[1]

if mode == "opencode":
    path, prefix = sys.argv[2], sys.argv[3]
    data = read(path, "json")
    if not isinstance(data, list):
        fail("debug skill did not print a JSON list")
    for item in data:
        if item.get("name") == "roonctl":
            loc = item.get("location", "")
            if not loc.startswith(prefix):
                fail(f"roonctl found but location is outside scratch: {loc}")
            print(f"debug skill: name=roonctl location={loc}")
            raise SystemExit(0)
    fail("roonctl not present in debug skill output")

elif mode == "openclaw":
    path, prefix = sys.argv[2], sys.argv[3]
    data = read(path, "json")
    for item in data.get("skills", []):
        if item.get("name") == "roonctl":
            if item.get("source") != "openclaw-managed":
                fail(f"roonctl source is not openclaw-managed: {item.get('source')}")
            if not item.get("modelVisible"):
                fail("roonctl is not modelVisible")
            print(
                "skills list: name=roonctl source=openclaw-managed "
                f"modelVisible=true eligible={str(item.get('eligible')).lower()}"
            )
            raise SystemExit(0)
    fail("roonctl not present in openclaw skills list")

elif mode == "omp-list":
    path, prefix = sys.argv[2], sys.argv[3]
    data = read(path, "json")
    for item in data.get("skills", []):
        if item.get("name") == "roonctl":
            if item.get("source") != "native:user":
                fail(f"roonctl source is not native:user: {item.get('source')}")
            location = item.get("filePath", "")
            if not location.startswith(prefix):
                fail(f"roonctl found but filePath is outside scratch: {location}")
            print(f"skill list: name=roonctl source=native:user filePath={location}")
            raise SystemExit(0)
    fail("roonctl not present in omp skill list")

elif mode == "stub":
    path, needle, label = sys.argv[2], sys.argv[3], sys.argv[4]
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            records = [json.loads(line) for line in fh if line.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read recorded requests: {exc}")
    for record in records:
        body = record.get("body") or {}
        for message in body.get("messages", []):
            if message.get("role") != "system":
                continue
            text = content_text(message.get("content"))
            if needle in text:
                pos = text.find(needle)
                snippet = text[max(0, pos - 90) : pos + len(needle) + 90]
                print(
                    f"{label} system prompt contains {needle!r}: "
                    f"...{one_line(snippet)}..."
                )
                raise SystemExit(0)
    fail(f"{label} system prompt did not contain {needle!r}")

elif mode == "grok":
    path = sys.argv[2]
    text = read(path)
    header = ""
    row = ""
    for line in text.splitlines():
        if "Skills (" in line:
            header = one_line(line, 120)
        if "roonctl" in line and "user" in line:
            row = one_line(line, 120)
    if not header:
        fail("grok inspect printed no Skills section")
    if not row:
        fail("grok inspect printed no roonctl user row")
    print(f"{header} -> {row}")

elif mode == "goose":
    path, prefix = sys.argv[2], sys.argv[3]
    text = read(path)
    for line in text.splitlines():
        if not line.startswith("roonctl") or "|" not in line:
            continue
        location = [part.strip() for part in line.split("|")][-1]
        if not location.startswith(prefix):
            fail(f"roonctl row found but location is outside scratch: {location}")
        print(f"skills list: row roonctl location={location}")
        raise SystemExit(0)
    fail("roonctl not present in goose skills list")

else:
    fail(f"unknown check mode: {mode}")
PY

# --- opencode ---------------------------------------------------------------
prove_opencode() {
    begin opencode
    info "opencode: installing opencode-ai@1.19.6"
    if ! npm_install opencode "opencode-ai@1.19.6"; then
        if npm_pkg_missing; then notrun "npm package opencode-ai@1.19.6 is unavailable (404/withdrawn)"; else fail "npm install opencode-ai@1.19.6 failed"; fi
        finish; return
    fi
    local H="$SCRATCH/h/opencode" CFG="$SCRATCH/h/opencode/.config" BIN="$NPM/opencode/node_modules/.bin/opencode"
    mkdir -p "$H" "$CFG"
    VERSION=$("$BIN" --version 2>/dev/null | head -n1 | tr -d '[:space:]')
    if ! env HOME="$H" XDG_CONFIG_HOME="$CFG" \
        XDG_DATA_HOME="$H/.local/share" XDG_CACHE_HOME="$H/.cache" \
        XDG_STATE_HOME="$H/.local/state" \
        "$ROONCTL" skill install --target opencode >> "$LOG" 2>&1; then
        fail "roonctl skill install --target opencode failed"; finish; return
    fi
    local skill="$CFG/opencode/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    local out="$OUTDIR/opencode.json"
    if ! (cd "$RUN" && env HOME="$H" XDG_CONFIG_HOME="$CFG" \
        XDG_DATA_HOME="$H/.local/share" XDG_CACHE_HOME="$H/.cache" \
        XDG_STATE_HOME="$H/.local/state" \
        "$BIN" debug skill) > "$out" 2>> "$LOG"; then
        fail "opencode debug skill failed"; finish; return
    fi
    local ev
    if ! ev=$(check opencode "$out" "$CFG/opencode" 2>> "$LOG"); then
        fail "opencode debug skill did not list roonctl"; finish; return
    fi
    pass "$ev"
    finish
}

# --- oh-my-pi (omp) ---------------------------------------------------------
prove_omp() {
    begin omp
    info "omp: installing bun and @oh-my-pi/pi-coding-agent@19.4.4"
    local H="$SCRATCH/h/omp" CFG="$SCRATCH/h/omp/piconfig" BUN_DIR="$SCRATCH/h/omp/.bun/bin"
    mkdir -p "$H" "$CFG"
    if [ ! -x "$BUN_DIR/bun" ]; then
        if ! curl -fsSL https://bun.sh/install -o "$INST/bun-install.sh" >> "$LOG" 2>&1; then
            fail "could not download bun installer"; finish; return
        fi
        # SHELL=/bin/sh keeps the installer from appending to a shell profile.
        if ! env HOME="$H" SHELL=/bin/sh BUN_INSTALL="$H/.bun" bash "$INST/bun-install.sh" >> "$LOG" 2>&1; then
            fail "bun installer failed"; finish; return
        fi
    fi
    if [ ! -x "$BUN_DIR/bun" ]; then fail "bun is not executable at $BUN_DIR/bun"; finish; return; fi
    if ! npm_install omp "@oh-my-pi/pi-coding-agent@19.4.4"; then
        if npm_pkg_missing; then notrun "npm package @oh-my-pi/pi-coding-agent@19.4.4 is unavailable (404/withdrawn)"; else fail "npm install @oh-my-pi/pi-coding-agent@19.4.4 failed"; fi
        finish; return
    fi
    local BIN="$NPM/omp/node_modules/.bin/omp"
    VERSION=$(PATH="$BUN_DIR:$PATH" "$BIN" --version 2>/dev/null | sed 's#^omp/##' | head -n1 | tr -d '[:space:]')
    if ! env HOME="$H" PI_CODING_AGENT_DIR="$CFG" PATH="$BUN_DIR:$PATH" \
        "$ROONCTL" skill install --target oh-my-pi >> "$LOG" 2>&1; then
        fail "roonctl skill install --target oh-my-pi failed"; finish; return
    fi
    local skill="$CFG/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    local out="$OUTDIR/omp-list.json"
    if ! (cd "$RUN" && env HOME="$H" PI_CODING_AGENT_DIR="$CFG" PATH="$BUN_DIR:$PATH" \
        "$BIN" skill list --json) > "$out" 2>> "$LOG"; then
        fail "omp skill list --json failed"; finish; return
    fi
    local ev
    if ! ev=$(check omp-list "$out" "$CFG" 2>> "$LOG"); then
        fail "omp skill list did not list roonctl"; finish; return
    fi

    # Stronger proof: the model-visible system prompt.
    if ! ensure_stub; then
        pass "$ev (system-prompt stub unavailable)"
        finish; return
    fi
    write_models_json "$CFG"
    local before req="$OUTDIR/omp-request.jsonl"
    before=$(stub_offset)
    if ! (cd "$RUN" && env HOME="$H" PI_CODING_AGENT_DIR="$CFG" PATH="$BUN_DIR:$PATH" \
        "$BIN" --provider stub --model skill-load-proof -p --mode json \
        --no-session --offline "Reply with OK") >> "$LOG" 2>&1; then
        pass "$ev (system-prompt run failed; see log)"
        finish; return
    fi
    stub_slice "$before" "$req"
    if ev2=$(check stub "$req" "- roonctl:" omp 2>> "$LOG"); then
        pass "$ev; $ev2"
    else
        pass "$ev (system prompt did not contain the skill line)"
    fi
    finish
}

# --- pi ---------------------------------------------------------------------
prove_pi() {
    begin pi
    info "pi: installing @mariozechner/pi-coding-agent@0.73.1"
    if ! npm_install pi "@mariozechner/pi-coding-agent@0.73.1"; then
        if npm_pkg_missing; then notrun "npm package @mariozechner/pi-coding-agent@0.73.1 is unavailable (404/withdrawn)"; else fail "npm install @mariozechner/pi-coding-agent@0.73.1 failed"; fi
        finish; return
    fi
    local H="$SCRATCH/h/pi" CFG="$SCRATCH/h/pi/piconfig" BIN="$NPM/pi/node_modules/.bin/pi"
    mkdir -p "$H" "$CFG"
    VERSION=$("$BIN" --version 2>&1 | head -n1 | tr -d '[:space:]')
    if ! env HOME="$H" PI_CODING_AGENT_DIR="$CFG" \
        "$ROONCTL" skill install --target pi >> "$LOG" 2>&1; then
        fail "roonctl skill install --target pi failed"; finish; return
    fi
    local skill="$CFG/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    if ! ensure_stub; then fail "local OpenAI-compatible stub did not start"; finish; return; fi
    write_models_json "$CFG"
    local ev="" attempt before req="$OUTDIR/pi-request.jsonl"
    for attempt in 1 2; do
        before=$(stub_offset)
        if ! (cd "$RUN" && env HOME="$H" PI_CODING_AGENT_DIR="$CFG" \
            "$BIN" --provider stub --model skill-load-proof -p --mode json \
            --no-session --offline "Reply with OK") >> "$LOG" 2>&1; then
            fail "pi --provider stub run failed"; finish; return
        fi
        # The stub writes the request from its handler thread; give it a moment.
        local i
        for i in $(seq 1 50); do
            [ "$(stub_offset)" -gt "$before" ] && break
            sleep 0.1
        done
        stub_slice "$before" "$req"
        ev=$(check stub "$req" "<name>roonctl</name>" pi 2>> "$LOG") && break
        ev=""
        [ "$attempt" -eq 1 ] && sleep 1
    done
    if [ -z "$ev" ]; then
        fail "pi system prompt did not contain roonctl (two attempts, $(stub_offset) request(s) recorded)"
        finish; return
    fi
    pass "$ev"
    finish
}

# --- OpenClaw ---------------------------------------------------------------
prove_openclaw() {
    begin openclaw
    info "openclaw: installing Node 26 runtime and openclaw@2026.12.2"
    if ! npm_install node26 "node@26.14.0"; then
        fail "could not install the Node 26 runtime that openclaw@2026.12.2 requires"; finish; return
    fi
    local NODE26="$NPM/node26/node_modules/.bin"
    local H="$SCRATCH/h/openclaw" STATE="$SCRATCH/h/openclaw/.openclaw"
    mkdir -p "$H" "$STATE"
    if ! PATH="$NODE26:$PATH" npm install --prefix "$NPM/openclaw" \
        --no-fund --no-audit --loglevel=error "openclaw@2026.12.2" >> "$LOG" 2>&1; then
        if npm_pkg_missing; then notrun "npm package openclaw@2026.12.2 is unavailable (404/withdrawn)"; else fail "npm install openclaw@2026.12.2 failed"; fi
        finish; return
    fi
    local BIN="$NPM/openclaw/node_modules/.bin/openclaw"
    VERSION=$(PATH="$NODE26:$PATH" "$BIN" --version 2>/dev/null | sed -E 's/^OpenClaw[[:space:]]+//' | awk '{print $1}' | head -n1)
    if ! env HOME="$H" OPENCLAW_STATE_DIR="$STATE" PATH="$NODE26:$PATH" \
        "$ROONCTL" skill install --target openclaw >> "$LOG" 2>&1; then
        fail "roonctl skill install --target openclaw failed"; finish; return
    fi
    local skill="$STATE/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    local out="$OUTDIR/openclaw.json"
    if ! (cd "$RUN" && env HOME="$H" OPENCLAW_STATE_DIR="$STATE" PATH="$NODE26:$PATH" \
        "$BIN" skills list --json) > "$out" 2>> "$LOG"; then
        fail "openclaw skills list --json failed"; finish; return
    fi
    local ev
    if ! ev=$(check openclaw "$out" "$STATE" 2>> "$LOG"); then
        fail "openclaw skills list did not list roonctl"; finish; return
    fi
    pass "$ev"
    finish
}

# --- Grok Build -------------------------------------------------------------
prove_grok() {
    begin grok
    info "grok: installing pinned 2.0.9 (falling back to the current stable channel)"
    local H="$SCRATCH/h/grok" BIN="$SCRATCH/h/grok/bin"
    mkdir -p "$H" "$BIN"
    if ! curl -fsSL https://x.ai/cli/install.sh -o "$INST/grok-install.sh" >> "$LOG" 2>&1; then
        fail "could not download the Grok installer"; finish; return
    fi
    local pinlog="$LOGDIR/grok-pin.log"
    : > "$pinlog"
    local pin_note=""
    if env HOME="$H" GROK_BIN_DIR="$BIN" bash "$INST/grok-install.sh" 2.0.9 >> "$pinlog" 2>&1 \
        && [ -x "$BIN/grok" ]; then
        pin_note="pinned 2.0.9"
    else
        pin_note=$(grep -m1 -E '404|not yet available' "$pinlog" | tr -s ' ' | tr -d '\r' || true)
        [ -n "$pin_note" ] || pin_note="pinned 2.0.9 install failed"
        rm -f "$BIN/grok" "$BIN/agent"
        if ! env HOME="$H" GROK_BIN_DIR="$BIN" bash "$INST/grok-install.sh" >> "$LOG" 2>&1 \
            || [ ! -x "$BIN/grok" ]; then
            notrun "$pin_note; current stable channel also failed"
            finish; return
        fi
        pin_note="$pin_note; installed current stable"
    fi
    VERSION=$("$BIN/grok" --version 2>/dev/null | awk '{print $2}' | head -n1)
    if ! env HOME="$H" GROK_HOME="$H/.grok" \
        "$ROONCTL" skill install --target grok-build >> "$LOG" 2>&1; then
        fail "roonctl skill install --target grok-build failed"; finish; return
    fi
    local skill="$H/.grok/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    local out="$OUTDIR/grok.txt"
    if ! (cd "$RUN" && env HOME="$H" GROK_HOME="$H/.grok" NO_COLOR=1 TERM=dumb \
        "$BIN/grok" inspect) > "$out" 2>> "$LOG"; then
        fail "grok inspect failed"; finish; return
    fi
    local ev
    if ! ev=$(check grok "$out" 2>> "$LOG"); then
        fail "grok inspect did not list roonctl"; finish; return
    fi
    pass "$pin_note; $ev"
    finish
}

# --- Goose ------------------------------------------------------------------
prove_goose() {
    begin goose
    info "goose: installing 1.61.1 (large binary)"
    local H="$SCRATCH/h/goose" BIN="$SCRATCH/h/goose/bin"
    mkdir -p "$H" "$BIN"
    if ! curl -fsSL https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh \
        -o "$INST/goose-install.sh" >> "$LOG" 2>&1; then
        fail "could not download the Goose installer"; finish; return
    fi
    if ! env HOME="$H" GOOSE_BIN_DIR="$BIN" GOOSE_VERSION=1.61.1 CONFIGURE=false \
        bash "$INST/goose-install.sh" >> "$LOG" 2>&1 || [ ! -x "$BIN/goose" ]; then
        if grep -qiE '404|not found|failed to download' "$LOG"; then
            notrun "goose 1.61.1 release artifact is unavailable (404/withdrawn)"
        else
            fail "goose 1.61.1 install failed"
        fi
        finish; return
    fi
    VERSION=$("$BIN/goose" --version 2>/dev/null | head -n1 | tr -d '[:space:]')
    if ! env HOME="$H" "$ROONCTL" skill install --target goose >> "$LOG" 2>&1; then
        fail "roonctl skill install --target goose failed"; finish; return
    fi
    local skill="$H/.agents/skills/roonctl/SKILL.md"
    [ -f "$skill" ] || { fail "skill file was not written to $skill"; finish; return; }
    local out="$OUTDIR/goose.txt"
    if ! (cd "$RUN" && env HOME="$H" "$BIN/goose" skills list) > "$out" 2>> "$LOG"; then
        fail "goose skills list failed"; finish; return
    fi
    local ev
    if ! ev=$(check goose "$out" "$H/.agents/skills" 2>> "$LOG"); then
        fail "goose skills list did not list roonctl"; finish; return
    fi
    pass "$ev"
    finish
}

# --- run --------------------------------------------------------------------
info "scratch root: $SCRATCH"
info "repo: $REPO"
for h in opencode omp pi openclaw grok goose; do
    should_run "$h" || continue
    "prove_$h"
done

END_TS=$(date +%s)
ELAPSED=$((END_TS - START_TS))

printf '\n=== skill-load proofs ===\n'
printf '%-9s %-11s %-10s %s\n' HARNESS STATUS VERSION EVIDENCE
while IFS=$'\t' read -r name status version evidence reason; do
    note=$evidence
    [ "$status" = NOT-RE-RUN ] && note=$reason
    printf '%-9s %-11s %-10s %s\n' "$name" "$status" "$version" "$note"
done < "$RESULTS"
printf '\ntotal wall time: %ss\n' "$ELAPSED"

while IFS=$'\t' read -r name status version evidence reason; do
    [ "$status" = FAIL ] && FAILS=$((FAILS + 1))
done < "$RESULTS"

if [ "$FAILS" -gt 0 ]; then
    printf 'result: %s harness(es) failed\n' "$FAILS" >&2
    exit 1
fi
printf 'result: no failures\n'
exit 0
