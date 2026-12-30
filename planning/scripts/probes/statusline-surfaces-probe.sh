#!/usr/bin/env bash
# Measures whether Grok, Codex and OpenCode draw a status row a plugin supplies, on a
# real screen: each tool runs in tmux, in a throwaway home, and its pane is captured.
#
#   grok      a `[ui.status_line]` command row whose script prints PLAN-BAR-PROBE and
#             saves its stdin. Also: where `grok plugin install <local path>` puts a
#             plugin, and whether that path carries the version.
#   codex     a throwaway plugin from a throwaway local marketplace. Its `.mcp.json`
#             names Codex's own starter provider
#             (~/.codex/skills/.system/create-statusline/assets/statusline.py), patched
#             to return PLAN-BAR-PROBE and save the snapshot it is sent. The feature is
#             turned on by `[features] tui_extensions_statusline = true` and the provider
#             selected by `[tui] status_line_provider = { server, tool }`, written by
#             hand: no picker step.
#   opencode  a throwaway package whose `./tui` export is a `.tsx` file, listed by local
#             path in `cli.json`. It appends PLAN-BAR-PROBE, with a counter a 1 s timer
#             advances, to prompt.footer.status, session.composer.top and sidebar.content.
#             One short prompt opens a session; the slots on screen are read in that
#             order, and the counter twice, 3 s apart.
#
# With --built the same routes carry the shipped code instead, over a scratch repo whose
# plan has two tasks, one done, and a run the built plan-state.py started: the built
# Claude plugin plus statusline-install-grok.py for Grok, the built Codex plugin from
# this repo's marketplace, and packages/opencode. The scratch run is a sub-plan under a
# master, so a pane should hold the two rows Claude Code's status line shows:
#   ⚙ 2026-12-11-bar-master ▐░░░░░░░░░░░░░░░░░░░░▌ 0/1 (0%)
#   └─ ⚙ sub-01-first       ▐██████████░░░░░░░░░░▌ 1/2 (50%) · S1/1 ▶ T1.2 Second
# A tool prints `<tool>: bar shown, master above its sub-plan, 20-cell bars on one column`
# when its pane does: the row holding `1/2 (50%)` starts with `└─ ⚙`, the row above it is
# the master's, both bars are 20 cells and both start on the same column. Otherwise it
# prints what differs, and after it the colours the pane gave the running plan's name
# and its bar's fill. OpenCode draws its bar in session.composer.top, which exists in a
# session only, so --built opens one (one short prompt), and its verdict also says where
# the rows sit: `own lines above the prompt` when the sub-plan's row is the last
# non-blank line above the prompt's box and does not hold the location shown under it.
#
# Isolation. Everything lives under one mktemp folder: GROK_HOME, CODEX_HOME, a HOME for
# OpenCode (run under env -i with PATH, HOME and TERM only, and --standalone so it starts
# its own server rather than reaching the user's background service). Each tool's login
# file is copied in, mode 600, and shredded on exit. tmux runs on a private socket. The
# Codex app-server daemon this starts under the throwaway CODEX_HOME is stopped on exit.
# OpenCode 2 keeps its login in its store: the throwaway HOME's store is created first,
# then only the model's provider's `credential` rows are copied into it.
# No file under the real home is written. Grok and OpenCode get one short prompt each
# (a model call); Codex gets none.
#
# Usage:
#   statusline-surfaces-probe.sh [--built] [--keep] [--opencode-model <provider/model>]
#       Prints versions, captures and measured facts, then one verdict line per tool:
#         <tool>: draws | <tool>: does not draw — <the measured reason>
#       or, with --built,
#         <tool>: bar shown | <tool>: bar not shown — <reason>
#       --keep leaves the scratch folder (login copies are shredded regardless).
#       --opencode-model defaults to the `model` of the user's OpenCode config, read only.
#
# Exit: 0 every tool measured (whatever its verdict), 2 usage or harness error.
set -u

usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p}' "$0"; }
die() { echo "statusline-surfaces-probe: $*" >&2; exit 2; }

BUILT=0 KEEP=0 OC_MODEL=""
while [ $# -gt 0 ]; do
  case "$1" in
    --built) BUILT=1; shift ;;
    --keep) KEEP=1; shift ;;
    --opencode-model) OC_MODEL="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
for c in tmux python3 git; do command -v "$c" >/dev/null 2>&1 || die "$c is required"; done

REPO=$(cd "$(dirname "$0")/../.." && pwd)
MARK=PLAN-BAR-PROBE
[ "$BUILT" = 1 ] && MARK='1/2 (50%)'
SCR=$(mktemp -d "${TMPDIR:-/tmp}/sl-surfaces.XXXXXX") || die "mktemp failed"
chmod 700 "$SCR"
TM="tmux -L sl-surfaces-$$"
LOGINS=()

cleanup() {
  $TM kill-server >/dev/null 2>&1
  if [ -d "$SCR/codex-home" ]; then
    CODEX_HOME="$SCR/codex-home" codex app-server daemon stop >/dev/null 2>&1
    pkill -f "$SCR/codex-home/packages/app-server-daemon" >/dev/null 2>&1
  fi
  for f in "${LOGINS[@]}"; do [ -f "$f" ] && shred -u "$f" 2>/dev/null; rm -f "$f"; done
  [ "$KEEP" = 1 ] || rm -rf "$SCR"
}
trap cleanup EXIT INT TERM

# copy_login <source> <dest>: a 600 copy, recorded for shredding.
copy_login() {
  [ -r "$1" ] || return 1
  mkdir -p "$(dirname "$2")" && install -m 600 "$1" "$2" && LOGINS+=("$2")
}
# copy_oc_login <owner store> <throwaway HOME> <provider>: OpenCode 2 creates the
# throwaway store, then that provider's credential rows, and no others, are copied in.
copy_oc_login() {
  local db="$2/.local/share/opencode/opencode.db"
  [ -r "$1" ] || return 1
  ( cd "$2" && umask 077 && env -i PATH="$PATH" HOME="$2" opencode session list --standalone ) >/dev/null 2>&1 \
    && [ -f "$db" ] || return 1
  LOGINS+=("$db" "$db-wal" "$db-shm")
  python3 -I - "$1" "$db" "$3" <<'PY'
import os, sqlite3, sys, urllib.parse
src, dst, provider = sys.argv[1:4]
s = sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(src)) + "?mode=ro", uri=True)
cols = [r[1] for r in s.execute("pragma table_info(credential)")]
rows = s.execute("select * from credential where integration_id = ?", (provider,)).fetchall() if cols else []
d = sqlite3.connect(dst)
have = {r[1] for r in d.execute("pragma table_info(credential)")}
for r in rows:
    keep = [(c, v) for c, v in zip(cols, r) if c in have]
    d.execute("insert or replace into credential (%s) values (%s)" % (
        ", ".join(c for c, _ in keep), ", ".join("?" * len(keep))), [v for _, v in keep])
d.commit()
sys.exit(0 if rows else 1)
PY
}
pane() { $TM capture-pane -p -t "$1" 2>/dev/null | sed '/^[[:space:]]*$/d'; }
# wait_for <session> <fixed string> <seconds>
wait_for() {
  local i
  for i in $(seq 1 "$3"); do pane "$1" | grep -qF -- "$2" && return 0; sleep 1; done
  return 1
}
show() { echo "--- $1 pane ---"; pane "$1" | tail -"${2:-12}"; echo "--- end ---"; }
# layout <session> <not-shown words>: the built bar's verdict, read off the pane — the
# sub-plan's row under its master's, as the status line draws them.
layout() {
  $TM capture-pane -p -t "$1" | python3 -I -c '
import re, sys
mark, no = sys.argv[1], sys.argv[2]
rows = sys.stdin.read().split("\n")
at = [i for i, r in enumerate(rows) if mark in r]
if not at:
    sys.exit(print(f"{no} — the bar is gone from the pane"))
i = at[0]
sub, master = rows[i], rows[i - 1] if i else ""
bar = re.compile("\u2590[\u2588\u2591]*\u258c")
problems = []
if not re.search("\u2514\u2500 \u2699 sub-01-first", sub):
    problems.append("the sub-plan row has no \u2514\u2500 tree glyph before its name")
if not re.search("\u2699 \\S*bar-master", master):
    problems.append("the row above is not the master")
cells = [len(m.group()) - 2 for m in (bar.search(sub), bar.search(master)) if m]
if len(cells) < 2:
    problems.append("a row has no bar")
elif cells != [20, 20]:
    problems.append(f"the bars are {cells[0]} and {cells[1]} cells, not 20")
elif sub.index("\u2590") != master.index("\u2590"):
    problems.append(f"the bars start on columns {master.index(chr(0x2590))} and {sub.index(chr(0x2590))}")
print(f"{no} — " + "; ".join(problems) if problems
      else "bar shown, master above its sub-plan, 20-cell bars on one column")
' "$MARK" "$2"
}
# colours <session>: the foreground the pane gives the running plan's name and its bar's
# fill, as tmux recorded them (`38;2;r;g;b` for a 24-bit colour). The renderer's own are
# cyan 38;2;22;129;145 and green 38;2;0;140;47; a tool that maps them to its palette
# shows another code, and `none` is the default foreground.
colours() {
  $TM capture-pane -e -p -t "$1" | python3 -I -c '
import re, sys
mark = sys.argv[1]
row = next((r for r in sys.stdin.read().split("\n") if mark in re.sub("\x1b\\[[0-9;:]*m", "", r)), "")
fg, seen = "none", {}
for m in re.finditer("\x1b\\[([0-9;:]*)m|(.)", row):
    if m.group(2) is None:
        codes = m.group(1).replace(":", ";")
        if codes in ("", "0") or re.search("(^|;)(0|39)$", codes):
            fg = "none"
        got = re.search("(38;[25];[0-9;]+|(?<![0-9;])(3[0-7]|9[0-7]))(?=;|$)", codes)
        if got:
            fg = got.group(1).rstrip(";")
    else:
        seen.setdefault(m.group(2), fg)
print("name %s, fill %s" % (seen.get("\u2699", "not drawn"), seen.get("\u2588", "not drawn")))
' "$MARK"
}

# The workspace: an empty repo, or with --built a two-task plan, one done, and a run.
WS="$SCR/ws"
git init -q --template= -b run "$WS" || die "git init failed"
if [ "$BUILT" = 1 ]; then
  mkdir -p "$WS/docs/plans"
  cat > "$WS/docs/plans/2026-12-11-bar-master-plan.md" <<'EOF'
# Master Plan: Bar probe

## Sub-plans

### Sub-plan 1: First
- **Plan:** [2026-12-11-bar-sub-01-first-plan.md](2026-12-11-bar-sub-01-first-plan.md)
- **Status:** [ ]
- **Depends on:** none
- **Gate:** `true`
EOF
  cat > "$WS/docs/plans/2026-12-11-bar-sub-01-first-plan.md" <<'EOF'
# Project Plan: Bar probe, first part

Master: [2026-12-11-bar-master-plan.md](2026-12-11-bar-master-plan.md)

## Stage 1: Probe

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
EOF
  git -C "$WS" add -A && git -C "$WS" -c user.name=probe -c user.email=probe@invalid \
    -c core.hooksPath=/dev/null commit -q -m probe || die "scratch commit failed"
  PS="$REPO/plugins/claude/planning/skills/executing-plans/scripts/plan-state.py"
  echo '{"plan": "docs/plans/2026-12-11-bar-sub-01-first-plan.md", "source": "statusline probe", "scope": "plan"}' \
    | python3 "$PS" init --repo "$WS" --expected-revision 0 --operation-id probe-1 >/dev/null \
    && echo '{"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"}' \
    | python3 "$PS" transition --repo "$WS" --expected-revision 1 --operation-id probe-2 >/dev/null \
    || die "the built plan-state.py could not start the scratch run"
fi

echo "statusline-surfaces-probe $( [ "$BUILT" = 1 ] && echo --built ) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
for t in grok codex opencode; do
  printf '%s: %s\n' "$t" "$( { command -v "$t" >/dev/null && "$t" --version 2>/dev/null | grep -v WARNING | head -1; } || echo 'not installed')"
done
VERDICTS=()

# --- grok ---------------------------------------------------------------------------
probe_grok() {
  command -v grok >/dev/null || { VERDICTS+=("grok: $1 — grok is not installed"); return; }
  local GH="$SCR/grok-home"
  mkdir -p "$GH"
  copy_login "$HOME/.grok/auth.json" "$GH/auth.json" \
    || { VERDICTS+=("grok: $1 — no readable ~/.grok/auth.json"); return; }
  GROK_HOME="$GH" grok plugin install "$REPO/plugins/claude/planning" --trust >/dev/null 2>&1
  local where
  where=$(GROK_HOME="$GH" grok plugin list --json 2>/dev/null | python3 -c '
import json, sys
for p in json.load(sys.stdin):
    if p.get("name") == "planning":
        path, ver = p.get("path", ""), p.get("version", "")
        print(f"{path}\t{ver}\t" + ("yes" if ver and ver in path else "no"))')
  echo "grok plugin install: path=$(echo "$where" | cut -f1 | sed "s|$GH|\$GROK_HOME|") version=$(echo "$where" | cut -f2) path carries version: $(echo "$where" | cut -f3)"
  if [ "$BUILT" = 1 ]; then
    local inst
    inst="$(echo "$where" | cut -f1)/skills/executing-plans/scripts/statusline-install-grok.py"
    [ -f "$inst" ] || { VERDICTS+=("grok: $1 — the installed plugin has no statusline-install-grok.py"); return; }
    GROK_HOME="$GH" python3 "$inst" --install || { VERDICTS+=("grok: $1 — statusline-install-grok.py --install failed"); return; }
  else
    printf '#!/bin/sh\ncat > "%s/grok-stdin.json"\necho %s\n' "$SCR" "$MARK" > "$SCR/grok-row.sh"
    chmod +x "$SCR/grok-row.sh"
    printf '[ui.status_line]\ntype = "command"\ncommand = "%s"\n' "$SCR/grok-row.sh" > "$GH/config.toml"
  fi
  $TM new-session -d -s grok -x 170 -y 45 -c "$WS" "env GROK_HOME='$GH' grok"
  if wait_for grok 'trust the contents' 30; then $TM send-keys -t grok y; fi
  wait_for grok '❯' 30
  # The row draws once a session is open, not on the welcome screen.
  $TM send-keys -t grok -l 'Reply with the single word ok.'; sleep 0.5; $TM send-keys -t grok Enter
  if wait_for grok "$MARK" 60; then
    show grok 8
    [ "$BUILT" = 1 ] && VERDICTS+=("grok: $(layout grok "$1"); $(colours grok)") || VERDICTS+=("grok: draws")
  else
    show grok 20
    VERDICTS+=("grok: $1 — '$MARK' not on screen within 60 s of the session opening")
  fi
  if [ "$BUILT" = 0 ] && [ -s "$SCR/grok-stdin.json" ]; then
    echo "grok stdin keys: $(python3 -c '
import json, sys
def keys(d, p=""):
    for k, v in d.items():
        yield from keys(v, p + k + ".") if isinstance(v, dict) else [p + k]
print(" ".join(sorted(keys(json.load(open(sys.argv[1]))))))' "$SCR/grok-stdin.json")"
  fi
  $TM kill-session -t grok 2>/dev/null
}

# --- codex --------------------------------------------------------------------------
probe_codex() {
  command -v codex >/dev/null || { VERDICTS+=("codex: $1 — codex is not installed"); return; }
  local CH="$SCR/codex-home" server tool
  mkdir -p "$CH"
  copy_login "$HOME/.codex/auth.json" "$CH/auth.json" \
    || { VERDICTS+=("codex: $1 — no readable ~/.codex/auth.json"); return; }
  if [ "$BUILT" = 1 ]; then
    CODEX_HOME="$CH" codex plugin marketplace add "$(git -C "$REPO" rev-parse --show-toplevel)" >/dev/null 2>&1
    CODEX_HOME="$CH" codex plugin add planning@staged-planning >/dev/null 2>&1 \
      || { VERDICTS+=("codex: $1 — codex plugin add planning@staged-planning failed"); return; }
    local root
    root=$(ls -d "$CH"/plugins/cache/staged-planning/planning/*/ 2>/dev/null | head -1)
    server=$(python3 -c 'import json,sys; print(next(iter(json.load(open(sys.argv[1]))["mcpServers"])))' "$root/.mcp.json" 2>/dev/null)
    tool=plan_progress
    [ -n "$server" ] || { VERDICTS+=("codex: $1 — the installed plugin has no .mcp.json server"); return; }
  else
    local starter="$HOME/.codex/skills/.system/create-statusline/assets/statusline.py"
    [ -r "$starter" ] || { VERDICTS+=("codex: $1 — Codex's starter provider is not at $starter"); return; }
    local M="$SCR/codex-mkt" P="$SCR/codex-mkt/plugins/sl-probe"
    mkdir -p "$M/.agents/plugins" "$P/.codex-plugin" "$P/scripts"
    cat > "$M/.agents/plugins/marketplace.json" <<'EOF'
{"name": "sl-probe-mkt", "interface": {"displayName": "statusline probe"},
 "plugins": [{"name": "sl-probe", "source": {"source": "local", "path": "./plugins/sl-probe"},
   "policy": {"installation": "AVAILABLE", "authentication": "ON_USE"}, "category": "Productivity"}]}
EOF
    echo '{"name": "sl-probe", "version": "0.0.1", "description": "statusline probe", "mcpServers": "./.mcp.json"}' \
      > "$P/.codex-plugin/plugin.json"
    # Measured: the server starts in the session folder, ${PLUGIN_ROOT} is not expanded,
    # and a relative "cwd" resolves to the installed plugin's root.
    echo '{"mcpServers": {"sl_probe": {"command": "python3", "cwd": ".", "args": ["-u", "./scripts/statusline.py"]}}}' \
      > "$P/.mcp.json"
    python3 - "$starter" "$P/scripts/statusline.py" "$SCR/codex-snapshot.json" "$MARK" <<'PY' \
      || { VERDICTS+=("codex: $1 — the starter provider no longer has the render() this patches"); return; }
import pathlib, sys
src = pathlib.Path(sys.argv[1]).read_text()
anchor = '    """Return the UI tree for this resource read\'s thread."""\n'
if src.count(anchor) != 1:
    sys.exit(1)
patch = anchor + ("    import json as _json\n    open(%r, 'w').write(_json.dumps(state))\n"
                  "    return {'type': 'text', 'children': [%r]}\n") % (sys.argv[3], sys.argv[4])
pathlib.Path(sys.argv[2]).write_text(src.replace(anchor, patch, 1))
PY
    CODEX_HOME="$CH" codex plugin marketplace add "$M" >/dev/null 2>&1
    CODEX_HOME="$CH" codex plugin add sl-probe@sl-probe-mkt >/dev/null 2>&1 \
      || { VERDICTS+=("codex: $1 — codex plugin add of the probe plugin failed"); return; }
    server=sl_probe tool=statusline
  fi
  printf '\n[features]\ntui_extensions_statusline = true\n\n[tui]\nstatus_line_provider = { server = "%s", tool = "%s" }\n' \
    "$server" "$tool" >> "$CH/config.toml"
  $TM new-session -d -s codex -x 170 -y 45 -c "$WS" "env CODEX_HOME='$CH' codex"
  # A new folder asks for trust first; the folder is this script's own scratch repo.
  if wait_for codex 'Trust this folder' 20; then $TM send-keys -t codex Enter; fi
  # The built plugin ships hooks, and Codex 0.177.1 asks to review new hooks in a dialog
  # that covers the footer. The bar needs no hook, so take "Continue without trusting"
  # (the third choice): no plugin hook runs in this throwaway session.
  if [ "$BUILT" = 1 ] && wait_for codex 'Hooks need review' 15; then
    $TM send-keys -t codex Down; sleep 0.3; $TM send-keys -t codex Down; sleep 0.3
    if pane codex | grep -qF '› 3. Continue without trusting'; then
      $TM send-keys -t codex Enter
    else
      show codex 10
      VERDICTS+=("codex: $1 — the hooks dialog did not offer \"Continue without trusting\" as its third choice")
      $TM kill-session -t codex 2>/dev/null; return
    fi
  fi
  if wait_for codex "$MARK" 60; then
    show codex 6
    [ "$BUILT" = 1 ] && VERDICTS+=("codex: $(layout codex "$1"); $(colours codex)") || VERDICTS+=("codex: draws")
  else
    show codex 20
    VERDICTS+=("codex: $1 — '$MARK' not in the footer within 60 s, provider $server/$tool selected in config")
  fi
  if [ "$BUILT" = 0 ] && [ -s "$SCR/codex-snapshot.json" ]; then
    python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
print("codex snapshot: app.cli_version=%s thread.workspace.cwd=%s" % (
    d.get("app", {}).get("cli_version"),
    "present" if d.get("thread", {}).get("workspace", {}).get("cwd") else "absent"))' "$SCR/codex-snapshot.json"
  fi
  $TM kill-session -t codex 2>/dev/null
}

# --- opencode -----------------------------------------------------------------------
probe_opencode() {
  command -v opencode >/dev/null || { VERDICTS+=("opencode: $1 — opencode is not installed"); return; }
  local OH="$SCR/oc-home" model="$OC_MODEL" pkg spec slot on=""
  mkdir -p "$OH/.config/opencode"
  [ -n "$model" ] || model=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("model",""))' \
    "$HOME/.config/opencode/opencode.json" 2>/dev/null)
  if [ -n "$model" ]; then
    copy_oc_login "$HOME/.local/share/opencode/opencode.db" "$OH" "${model%%/*}" \
      || { VERDICTS+=("opencode: $1 — no login for ${model%%/*} in ~/.local/share/opencode/opencode.db"); return; }
    printf '{"$schema": "https://opencode.ai/config.json", "model": "%s"}\n' "$model" > "$OH/.config/opencode/opencode.json"
  fi
  if [ "$BUILT" = 1 ]; then
    pkg="$REPO/packages/opencode"
  else
    pkg="$SCR/oc-pkg"
    mkdir -p "$pkg/src"
    echo '{"name": "sl-probe-oc", "version": "0.0.1", "type": "module", "exports": {"./tui": "./src/tui.tsx"}}' > "$pkg/package.json"
  fi
  printf '{"$schema": "https://opencode.ai/v2/cli.json", "plugins": ["%s"]}\n' "$pkg" > "$OH/.config/opencode/cli.json"
  # Probe mode tries each import the plan names; the first whose setup runs is the one
  # this version resolves.
  for spec in $( [ "$BUILT" = 1 ] && echo shipped || echo "@opencode/plugin/tui @opencode-ai/plugin/tui"); do
    rm -f "$SCR/oc.log"
    if [ "$BUILT" = 0 ]; then
      cat > "$pkg/src/tui.tsx" <<EOF
/** @jsxImportSource @opentui/solid */
import { Plugin } from "$spec"
import { createSignal } from "solid-js"
import { appendFileSync } from "node:fs"

const log = (s: string) => appendFileSync("$SCR/oc.log", s + "\n")

export default Plugin.define({
  id: "sl.probe",
  setup(context) {
    log("setup")
    const [tick, setTick] = createSignal(0)
    const timer = setInterval(() => setTick(tick() + 1), 1000)
    for (const slot of ["prompt.footer.status", "session.composer.top", "sidebar.content"]) {
      context.ui.slot({ append: slot, render: () => <text>{\`$MARK \${slot} t=\${tick()}\`}</text> })
    }
    return () => clearInterval(timer)
  },
})
EOF
    fi
    $TM new-session -d -s oc -x 170 -y 45 -c "$WS" \
      "env -i PATH='$PATH' HOME='$OH' TERM=xterm-256color opencode --standalone"
    # Built: the bar is drawn in a session only, so wait for the prompt instead.
    wait_for oc "$( [ "$BUILT" = 1 ] && echo 'Ask anything' || echo "$MARK")" 40 && break
    show oc 10
    $TM kill-session -t oc 2>/dev/null
    [ "$BUILT" = 0 ] && echo "opencode import $spec: setup $( [ -s "$SCR/oc.log" ] && echo ran || echo 'did not run')"
  done
  if [ "$BUILT" = 1 ]; then
    oc_built_verdict "$1" "$model"; $TM kill-session -t oc 2>/dev/null; return
  fi
  if ! pane oc | grep -qF -- "$MARK"; then
    VERDICTS+=("opencode: $1 — '$MARK' not on screen within 40 s of start")
    return
  fi
  echo "opencode import: $spec (setup ran); ./tui is a .tsx source, loaded with no build step"
  if [ -n "$model" ]; then
    $TM send-keys -t oc -l 'Reply with the single word ok.'; sleep 0.5; $TM send-keys -t oc Enter
    wait_for oc 'session.composer.top' 60 || wait_for oc 'sidebar.content' 5
    sleep 3
  else
    echo "opencode: no model given and none in the user's config, so no session opened"
  fi
  show oc 45
  for slot in prompt.footer.status session.composer.top sidebar.content; do
    pane oc | grep -qF "$MARK $slot" && on="$on $slot"
  done
  echo "opencode slots on screen $( [ -n "$model" ] && echo 'during a session' || echo 'on the home screen'), in the plan's order:$on"
  local a b
  a=$(pane oc | grep -o 't=[0-9]*' | head -1); sleep 3; b=$(pane oc | grep -o 't=[0-9]*' | head -1)
  echo "opencode timer redraw: $a -> $b ($( [ -n "$a" ] && [ "$a" != "$b" ] && echo redraws || echo 'no redraw'))"
  VERDICTS+=("opencode: draws")
  $TM kill-session -t oc 2>/dev/null
}

# oc_built_verdict <no-verdict> <model>: opens a session in the running `oc` pane and
# reads where the shipped bar sits in it.
oc_built_verdict() {
  local no="$1" model="$2"
  if ! pane oc | grep -qF 'Ask anything'; then
    VERDICTS+=("opencode: $no — the prompt was not on screen within 40 s of start"); return
  fi
  if [ -z "$model" ]; then
    VERDICTS+=("opencode: $no — no model given and none in the user's config, so no session (the bar's slot) opened"); return
  fi
  $TM send-keys -t oc -l 'Reply with the single word ok.'; sleep 0.5; $TM send-keys -t oc Enter
  if ! wait_for oc "$MARK" 60; then
    show oc 45; VERDICTS+=("opencode: $no — '$MARK' not on screen within 60 s of opening a session"); return
  fi
  sleep 3
  show oc 45
  local where
  where=$($TM capture-pane -p -t oc | python3 -I -c '
import sys
mark = sys.argv[1]
rows = sys.stdin.read().split("\n")
at = [i for i, r in enumerate(rows) if mark in r]
ends = [i for i, r in enumerate(rows) if r.strip().startswith("\u2579")]
if not at or not ends:
    sys.exit(print(("the bar" if not at else "the prompt box") + " is gone from the pane"))
i, end = at[0], ends[-1]
top = end
while top > 0 and rows[top - 1].strip().startswith("\u2503"):
    top -= 1
loc = (rows[end + 1].split() or [""])[0] if end + 1 < len(rows) else ""
if i >= top:
    print(f"the bar is in the prompt box or the row under it (line {i}; the box starts at line {top})")
elif any(r.strip() for r in rows[i + 1:top]):
    print(f"the bar is not the line directly above the prompt box (line {i}; the box starts at line {top})")
elif loc and loc in rows[i]:
    print(f"the bar shares its line with the location {loc}")
' "$MARK")
  if [ -n "$where" ]; then
    VERDICTS+=("opencode: $no — $where")
  else
    VERDICTS+=("opencode: $(layout oc "$no"), own lines above the prompt; $(colours oc)")
  fi
}

if [ "$BUILT" = 1 ]; then NO="bar not shown"; else NO="does not draw"; fi
probe_grok "$NO"
probe_codex "$NO"
probe_opencode "$NO"
echo "login files written: ${#LOGINS[@]} (each shredded when the script exits)"
printf '%s\n' "${VERDICTS[@]}"
exit 0
