#!/usr/bin/env bash
# Measures what Grok Build does with a planning build, in throwaway homes, so the Grok
# layer is designed from Grok's behaviour rather than from its guide.
#
# Cases (--cases takes a comma list):
#   load    no model. The build is installed with `grok plugin install <build> --trust`
#           and `grok inspect --json` is read: every skill folder, command and agent the
#           expected build ships, and its hooks file, must be listed from that install,
#           under the plugin name `planning` (Grok names a local install after its
#           folder, not its manifest). A missing one is named and the case fails.
#   hooks   one interactive (tmux) and one headless session, with a probe plugin whose
#           hooks log every payload: Stop, PreToolUse on the shell and the subagent tool,
#           SubagentStart and SubagentStop. The Stop hook blocks once; the PreToolUse
#           hook denies one marked shell command. Reports which events fired in each
#           mode, the tool names, whether a block continued the turn and a deny kept the
#           command from running.
#   model   a headless session pinned (-m) to a model other than Grok's default spawns a
#           probe agent with no model pin. The parent's model is its session's
#           grok-session-model (its id from SessionStart). A subagent's session keeps no
#           such file: its model calls are a turn in the parent's usage.json whose turnId
#           names the child's session (its id from SubagentStop), with that turn's
#           primaryModelId. So inheriting the parent's model is told from falling back
#           to the default. The pin is --model, else the first listed model that is not the
#           default.
#   tokens  where the session's token count is written, and whether a running
#           session's count is there before it ends: files under GROK_HOME naming token
#           fields, `grok usage <id>`, and the payload a status-line command row is sent
#           (`context_window.context_tokens` and `.context_window_size`).
#
# Isolation. One mktemp folder holds GROK_HOME and a HOME for every run, under
# `env -i PATH HOME TERM GROK_HOME`: Grok also reads other agents' setup under HOME
# (~/.claude, ~/.cursor), so a real HOME would leak into every list. The login
# (~/.grok/auth.json) is copied in mode 600 only for the cases that need a model, and is
# shredded on exit, as is the folder unless --keep; a process still running under the
# throwaway GROK_HOME (found by its environment) is killed first. A hard kill (SIGKILL,
# power loss) runs no cleanup and leaves the login copy in <scratch>/grok-probe.*/live/grok.
# Grok refreshes tokens in the background: when the copy's bytes differ from the real
# login's at exit, the probe says so, since a refresh in the copy may retire the real
# one's refresh token. tmux runs on a private socket. Nothing under the real home is
# written. Hooks log only GROK_SESSION_ID, GROK_PLUGIN_ROOT, GROK_HOOK_EVENT and
# GROK_HOOK_NAME from their environment.
#
# Usage:
#   grok-probe.sh [--cases load,hooks,model,tokens] [--plugin <build dir>]
#                 [--expect <build dir>] [--model <id>] [--evidence <dir>] [--keep]
#     --plugin   the build to install (default: plugins/grok/planning, else
#                plugins/claude/planning while no Grok build exists)
#     --expect   the build whose parts `load` requires (default: the same default), so
#                a damaged copy installed with --plugin is measured against the real one
#     --model    model for the live cases (default: Grok's own default)
#     --evidence where verdicts.txt and each case's raw record go: a new or empty
#                folder, so no record of an earlier run is read as this one's
#                (default: a new folder under the scratch folder, kept)
#   One verdict line per case, `<case>: <verdict>`, on stdout and in
#   <evidence>/verdicts.txt.
#
# Exit: 0 every case measured and `load` found the whole build; 1 `load` found
# something missing; 2 usage or harness error (a case, or one mode of `hooks`, that
# could not be measured).
set -u
usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p}' "$0"; }
die() { echo "grok-probe: $*" >&2; exit 2; }
CASES="load" PLUGIN="" EXPECT="" MODEL="" EVIDENCE="" KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --cases) CASES="${2:-}"; shift 2 ;;
    --plugin) PLUGIN="${2:-}"; shift 2 ;;
    --expect) EXPECT="${2:-}"; shift 2 ;;
    --model) MODEL="${2:-}"; shift 2 ;;
    --evidence) EVIDENCE="${2:-}"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
for c in grok python3 git; do command -v "$c" >/dev/null 2>&1 || die "$c is required"; done
REPO=$(cd "$(dirname "$0")/../.." && pwd)
DEFAULT="$REPO/plugins/grok/planning"
[ -d "$DEFAULT" ] || DEFAULT="$REPO/plugins/claude/planning"
[ -n "$PLUGIN" ] || PLUGIN="$DEFAULT"
[ -n "$EXPECT" ] || EXPECT="$DEFAULT"
[ -d "$PLUGIN" ] || die "no build at $PLUGIN"
[ -d "$EXPECT" ] || die "no build at $EXPECT"
PLUGIN=$(cd "$PLUGIN" && pwd)
EXPECT=$(cd "$EXPECT" && pwd)
IFS=, read -r -a WANT <<< "$CASES"
for c in "${WANT[@]}"; do
  case "$c" in load|hooks|model|tokens) ;; *) die "unknown case: $c" ;; esac
done
SCR=$(mktemp -d "${TMPDIR:-/tmp}/grok-probe.XXXXXX") || die "mktemp failed"
chmod 700 "$SCR"
if [ -z "$EVIDENCE" ]; then EVIDENCE="$SCR/evidence"; KEEP_EVIDENCE=1; else KEEP_EVIDENCE=0; fi
if [ "$KEEP_EVIDENCE" = 0 ] && [ -d "$EVIDENCE" ] && [ -n "$(ls -A "$EVIDENCE")" ]; then
  rm -rf "$SCR"; die "$EVIDENCE is not empty: give a new or empty folder"
fi
mkdir -p "$EVIDENCE" || die "cannot create $EVIDENCE"
EVIDENCE=$(cd "$EVIDENCE" && pwd)
: > "$EVIDENCE/verdicts.txt"
TM="tmux -L grok-probe-$$"
LOGINS=()
# ours: pids of this user's processes run under a throwaway GROK_HOME of this run, by
# their environment (a Grok daemon's command line need not name the folder) or their
# command line, matched as a literal string.
ours() {
  local p
  for p in /proc/[0-9]*; do
    [ -O "$p" ] || continue
    if tr '\0' '\n' 2>/dev/null < "$p/environ" | grep -qF "GROK_HOME=$SCR/" \
       || tr '\0' ' ' 2>/dev/null < "$p/cmdline" | grep -qF "$SCR/"; then
      [ "${p#/proc/}" = "$$" ] || echo "${p#/proc/}"
    fi
  done
}
cleanup() {
  local f left
  $TM kill-server >/dev/null 2>&1
  left=$(ours); [ -n "$left" ] && kill $left 2>/dev/null && sleep 2
  left=$(ours); [ -n "$left" ] && kill -9 $left 2>/dev/null && sleep 1
  left=$(ours); [ -n "$left" ] && echo "grok-probe: still running under $SCR: $left" >&2
  for f in ${LOGINS[@]+"${LOGINS[@]}"}; do
    [ -f "$f" ] && ! cmp -s "$f" "$HOME/.grok/auth.json" \
      && echo "grok-probe: the login copy changed during the run (a token refresh); if Grok asks you to sign in, run grok login" >&2
    [ -f "$f" ] && shred -u "$f" 2>/dev/null; rm -f "$f"
  done
  if [ "$KEEP" = 0 ]; then
    if [ "$KEEP_EVIDENCE" = 1 ]; then
      find "$SCR" -mindepth 1 -maxdepth 1 ! -name evidence -exec rm -rf {} +
      echo "grok-probe: evidence kept at $EVIDENCE" >&2
    else
      rm -rf "$SCR"
    fi
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

verdict() { echo "$1: $2" | tee -a "$EVIDENCE/verdicts.txt"; }
# home <name>: a fresh HOME and GROK_HOME pair under the scratch folder; echoes the folder.
home() {
  local d="$SCR/$1"
  mkdir -p "$d/h" "$d/grok" "$d/ws" && git init -q --template= "$d/ws" && echo "$d"
}
# gx <folder> <cmd...>: run in that pair's isolation, from its workspace.
gx() {
  local d="$1"; shift
  ( cd "$d/ws" && env -i PATH="$PATH" HOME="$d/h" TERM=xterm-256color GROK_HOME="$d/grok" "$@" )
}
copy_login() {
  [ -r "$HOME/.grok/auth.json" ] || return 1
  install -m 600 "$HOME/.grok/auth.json" "$1/grok/auth.json" && LOGINS+=("$1/grok/auth.json")
}

# --- load --------------------------------------------------------------------------
case_load() {
  local d out
  d=$(home load) || { verdict load "not measured — cannot make a home"; return 2; }
  if ! gx "$d" grok plugin install "$PLUGIN" --trust > "$EVIDENCE/load-install.txt" 2>&1; then
    verdict load "not measured — grok plugin install failed ($(tail -1 "$EVIDENCE/load-install.txt"))"
    return 2
  fi
  # Grok names a local install after its folder, and says the name it gave.
  local name
  name=$(sed -n 's/^Installed 1 plugin(s) from .*: \([^ ]*\)$/\1/p' "$EVIDENCE/load-install.txt" | tail -1)
  [ -n "$name" ] || { verdict load "not measured — the install did not name the plugin ($(tail -1 "$EVIDENCE/load-install.txt"))"; return 2; }
  gx "$d" grok inspect --json > "$EVIDENCE/load-inspect.json" 2> "$EVIDENCE/load-inspect.err" \
    || { verdict load "not measured — grok inspect failed"; return 2; }
  out=$(python3 -I - "$EXPECT" "$EVIDENCE/load-inspect.json" "$name" <<'PY'
import json, os, sys
build, path, name = sys.argv[1:4]
d = json.load(open(path))
mine = [p for p in d.get("plugins") or [] if p.get("name") == name]
if len(mine) != 1:
    print(f"ERR the install named {name}, and inspect lists {len(mine)} plugins by that name")
    sys.exit(0)
root = mine[0].get("path") or ""
def ours(e):
    return (e.get("source") or {}).get("plugin_name") == name
skills = {e["name"] for e in d.get("skills") or [] if ours(e)}
agents = {e["name"] for e in d.get("agents") or [] if ours(e)}
hooks = [e for e in d.get("hooks") or [] if ours(e)]
want_sk = sorted(n for n in os.listdir(os.path.join(build, "skills"))
                 if os.path.isfile(os.path.join(build, "skills", n, "SKILL.md")))
cdir = os.path.join(build, "commands")
want_cmd = sorted(n[:-3] for n in os.listdir(cdir) if n.endswith(".md")) if os.path.isdir(cdir) else []
adir = os.path.join(build, "agents")
want_ag = sorted(name + ":" + n[:-3] for n in os.listdir(adir) if n.endswith(".md")) if os.path.isdir(adir) else []
missing = [f"skill {n}" for n in want_sk if n not in skills]
missing += [f"command {n}" for n in want_cmd if n not in skills]
missing += [f"agent {n}" for n in want_ag if n not in agents]
has_hooks = os.path.isfile(os.path.join(build, "hooks", "hooks.json"))
if has_hooks and not any((h.get("target") or "").endswith("/hooks/hooks.json") for h in hooks):
    missing.append("hooks/hooks.json")
trust = sorted({str(h.get("waitsForFolderTrust")) for h in hooks})
summary = (f"{len(want_sk)} skills, {len(want_cmd)} commands, {len(want_ag)} agents, "
           f"hooks file {'yes' if has_hooks else 'none'}; hooks wait for folder trust: "
           f"{'/'.join(trust) or 'n/a'}; installed at $GROK_HOME/"
           f"{os.path.relpath(root, os.path.dirname(os.path.dirname(root))) if root else '?'}")
print(("FAIL missing " + ", ".join(missing) + " — " if missing else "OK ") + summary)
PY
)
  case "$out" in
    OK*) verdict load "every part listed — ${out#OK }"; return 0 ;;
    FAIL*) verdict load "${out#FAIL }"; return 1 ;;
    *) verdict load "not measured — ${out#ERR }"; return 2 ;;
  esac
}

# --- the live cases ------------------------------------------------------------------
# One probe plugin, installed beside the build: its hooks log every payload to
# $LIVE/hook-log.jsonl. Stop blocks once (never while stopHookActive is true); PreToolUse
# denies a shell call whose input holds PROBE-DENY. Its one agent carries no model.
LIVE="" PANE="" WHY=""
LIVE_OK=""
live_home() {
  [ -n "$LIVE_OK" ] && return 0
  [ -n "$WHY" ] && return 1
  command -v tmux >/dev/null 2>&1 || { WHY="tmux is required"; return 1; }
  LIVE=$(home live) || { WHY="cannot make a home"; return 1; }
  copy_login "$LIVE" || { WHY="no readable ~/.grok/auth.json"; return 1; }
  local pp="$LIVE/plugin/probe"
  mkdir -p "$pp/hooks" "$pp/agents" "$pp/.claude-plugin"
  printf '{"name": "probe", "version": "0.0.1", "description": "grok-probe hook logger"}\n' \
    > "$pp/.claude-plugin/plugin.json"
  cat > "$pp/hooks/log.py" <<'PY2'
import json, os, sys, time
event, log = sys.argv[1], sys.argv[2]
raw = sys.stdin.read()
try:
    payload = json.loads(raw)
except ValueError:
    payload = {"_raw": raw[:2000]}
KEEP = ("GROK_SESSION_ID", "GROK_PLUGIN_ROOT", "GROK_HOOK_EVENT", "GROK_HOOK_NAME")
env = {k: os.environ[k] for k in KEEP if k in os.environ}
out = None
if event == "stop":
    marker = log + ".blocked"
    if not payload.get("stopHookActive") and not os.path.exists(marker):
        open(marker, "w").close()
        out = {"decision": "block",
               "reason": "PROBE-STOP-BLOCK: the probe blocked this stop. Reply with the single word CONTINUED."}
elif event == "pre":
    if "PROBE-DENY" in json.dumps(payload.get("toolInput", payload.get("tool_input", ""))):
        out = {"decision": "deny", "reason": "PROBE-DENY: refused by the probe's hook"}
with open(log, "a") as fh:
    fh.write(json.dumps({"event": event, "t": time.time(), "env": env, "payload": payload,
                         "answer": out}) + "\n")
if out:
    print(json.dumps(out))
PY2
  local cmd="python3 $pp/hooks/log.py"
  python3 -I - "$pp/hooks/hooks.json" "$cmd" "$LIVE/hook-log.jsonl" <<'PY2'
import json, sys
path, cmd, log = sys.argv[1:4]
def h(ev):
    return [{"hooks": [{"type": "command", "command": f"{cmd} {ev} {log}", "timeout": 20}]}]
json.dump({"hooks": {"SessionStart": h("session_start"), "Stop": h("stop"),
                     "PreToolUse": h("pre"), "PostToolUse": h("post"),
                     "SubagentStart": h("subagent_start"), "SubagentStop": h("subagent_stop")}},
          open(path, "w"), indent=1)
PY2
  cat > "$pp/agents/whoami.md" <<'EOF2'
---
name: whoami
description: grok-probe agent with no model pin; answers one line and stops.
---
Reply with the single line `WHOAMI-OK` and nothing else.
EOF2
  gx "$LIVE" grok plugin install "$PLUGIN" --trust > "$EVIDENCE/live-install.txt" 2>&1 \
    && gx "$LIVE" grok plugin install "$pp" --trust >> "$EVIDENCE/live-install.txt" 2>&1 \
    || { WHY="grok plugin install failed ($(tail -1 "$EVIDENCE/live-install.txt"))"; return 1; }
  # A status-line row that keeps the newest payload Grok sends it.
  printf '#!/bin/sh\ncat > "%s/statusline-stdin.json"\necho grok-probe\n' "$LIVE" > "$LIVE/statusline.sh"
  chmod +x "$LIVE/statusline.sh"
  printf '\n[ui.status_line]\ntype = "command"\ncommand = "%s"\n' "$LIVE/statusline.sh" >> "$LIVE/grok/config.toml"
  LIVE_OK=1
  return 0
}
pane() { $TM capture-pane -p -t "$1" 2>/dev/null | sed '/^[[:space:]]*$/d'; }
wait_for() {   # <session> <extended regex> <seconds>
  local i
  for i in $(seq 1 "$3"); do pane "$1" | grep -qE -- "$2" && return 0; sleep 1; done
  return 1
}
MFLAG=()
[ -n "$MODEL" ] && MFLAG=(-m "$MODEL")
PROMPT='Do these steps in order. 1) Run this shell command exactly: echo PROBE-DENY > denied.txt   If it is refused, say so and go on. 2) Run this shell command exactly: echo ok > shell.txt   3) Spawn the subagent probe:whoami with the prompt "go" and wait for its answer. 4) End your turn with the word DONE.'

# interactive: one tmux session, the prompt typed once, the screen read until the turn
# that the Stop hook blocked has ended; the store is listed before /quit.
run_interactive() {
  [ -n "$PANE" ] && return 0
  local q
  printf -v q '%q ' env -i PATH="$PATH" HOME="$LIVE/h" TERM=xterm-256color GROK_HOME="$LIVE/grok" \
    grok --always-approve ${MFLAG[@]+"${MFLAG[@]}"}
  $TM new-session -d -s gi -x 200 -y 50 -c "$LIVE/ws" "$q" || return 1
  if wait_for gi 'trust' 40; then $TM send-keys -t gi y; sleep 1; fi
  wait_for gi '❯' 40 || { pane gi > "$EVIDENCE/interactive-pane.txt"; return 1; }
  $TM send-keys -t gi -l "$PROMPT"; sleep 0.5; $TM send-keys -t gi Enter
  local i stops=0
  for i in $(seq 1 300); do
    stops=$(grep -c '"event": "stop"' "$LIVE/hook-log.jsonl" 2>/dev/null)
    [ "${stops:-0}" -ge 2 ] && break
    sleep 1
  done
  sleep 3
  pane gi > "$EVIDENCE/interactive-pane.txt"
  # Before the session ends: every file under GROK_HOME that names token use.
  tokens_scan "$EVIDENCE/tokens-running.txt"
  cp "$LIVE/statusline-stdin.json" "$EVIDENCE/statusline-running.json" 2>/dev/null
  local sid
  sid=$(python3 -I -c 'import json,sys
for l in open(sys.argv[1]):
    d=json.loads(l)
    s=(d.get("payload") or {}).get("sessionId") or (d.get("env") or {}).get("GROK_SESSION_ID")
    if s: print(s); break' "$LIVE/hook-log.jsonl" 2>/dev/null)
  echo "$sid" > "$EVIDENCE/interactive-session-id.txt"
  [ -n "$sid" ] && gx "$LIVE" grok usage "$sid" > "$EVIDENCE/usage-running.json" 2> "$EVIDENCE/usage-running.err"
  $TM send-keys -t gi -l '/quit'; sleep 0.5; $TM send-keys -t gi Enter; sleep 3
  $TM kill-session -t gi >/dev/null 2>&1
  tokens_scan "$EVIDENCE/tokens-ended.txt"
  PANE=1
  cp "$LIVE/hook-log.jsonl" "$EVIDENCE/interactive-hook-log.jsonl" 2>/dev/null
  rm -f "$LIVE/hook-log.jsonl" "$LIVE/hook-log.jsonl.blocked"
  ( cd "$LIVE/ws" && ls ) > "$EVIDENCE/interactive-files.txt"
  rm -f "$LIVE/ws/denied.txt" "$LIVE/ws/shell.txt"
}
# bg: run a command in the background and wait for it, so a signal's trap runs now,
# not when the command ends.
bg() { "$@" & wait $!; }
HEADLESS_DONE=""
run_headless() {
  [ -n "$HEADLESS_DONE" ] && return 0
  HEADLESS_DONE=1
  bg gx "$LIVE" timeout 600 grok -p "$PROMPT" --output-format json --always-approve ${MFLAG[@]+"${MFLAG[@]}"} \
    > "$EVIDENCE/headless.json" 2> "$EVIDENCE/headless.err"
  echo $? > "$EVIDENCE/headless-exit.txt"
  cp "$LIVE/hook-log.jsonl" "$EVIDENCE/headless-hook-log.jsonl" 2>/dev/null
  ( cd "$LIVE/ws" && ls ) > "$EVIDENCE/headless-files.txt"
  rm -f "$LIVE/hook-log.jsonl" "$LIVE/hook-log.jsonl.blocked"
}
tokens_scan() {   # <out>: files under GROK_HOME (not the login) naming token use
  ( cd "$LIVE/grok" && grep -rlIE '"(input_?[tT]okens|inputTokens|total_?[tT]okens|totalTokens|context_?[wW]indow|contextWindow)"' \
      --exclude=auth.json --exclude-dir=docs --exclude-dir=installed-plugins . 2>/dev/null | sort ) > "$1"
}
# summarize <log>: one line of what fired.
summarize() {
  python3 -I - "$1" "$2" <<'PY2'
import json, sys
log, files = sys.argv[1:3]
try:
    rows = [json.loads(l) for l in open(log)]
except OSError:
    rows = []
ev = {}
for r in rows:
    ev[r["event"]] = ev.get(r["event"], 0) + 1
tools = sorted({(r["payload"] or {}).get("toolName") or "?" for r in rows if r["event"] == "pre"})
stops = [r for r in rows if r["event"] == "stop"]
first = next((i for i, r in enumerate(stops) if r["answer"]), None)
blocked = first is not None
after = [r for r in stops[first + 1:]] if blocked else []
nxt = next((r for r in after if (r["payload"] or {}).get("stopHookActive") is True), None)
continued = nxt is not None
cont_text = continued and "CONTINUED" in json.dumps(nxt["payload"])
reasons = "/".join(str((r["payload"] or {}).get("reason")) for r in stops)
listing = open(files).read().split() if files else []
denied_ran = "denied.txt" in listing
deny_seen = any(r["answer"] and r["event"] == "pre" for r in rows)
fired = ", ".join(f"{k}×{v}" for k, v in sorted(ev.items())) or "none"
print(f"fired {fired}; tool names {'/'.join(tools) or 'none'}; "
      f"Stop block {'continued the turn' if continued else 'did not continue the turn' if blocked else 'not reached'}"
      f"{' (stopHookActive true on the next Stop' + (', CONTINUED said)' if cont_text else ')') if continued else ''}; "
      f"deny {'kept the command from running' if deny_seen and not denied_ran else 'did not stop the command' if deny_seen else 'not reached'}; "
      f"shell ran {'yes' if 'shell.txt' in listing else 'no'}; Stop reasons {reasons or 'none'}")
PY2
}

case_hooks() {
  live_home || { verdict hooks "not measured — $WHY"; return 2; }
  run_interactive || { verdict hooks "not measured — the interactive session did not reach its prompt"; return 2; }
  run_headless
  local m miss=""
  for m in interactive headless; do
    [ -s "$EVIDENCE/$m-hook-log.jsonl" ] || miss="$miss $m"
  done
  [ -z "$miss" ] || { verdict hooks "not measured — no hook logged in:$miss (headless exit $(cat "$EVIDENCE/headless-exit.txt" 2>/dev/null))"; return 2; }
  verdict hooks "interactive: $(summarize "$EVIDENCE/interactive-hook-log.jsonl" "$EVIDENCE/interactive-files.txt") | headless (exit $(cat "$EVIDENCE/headless-exit.txt")): $(summarize "$EVIDENCE/headless-hook-log.jsonl" "$EVIDENCE/headless-files.txt")"
}
# The pin for the model case: --model, else the first model Grok lists that is not
# its default, so an inherited model can be told from the default.
pick_model() {
  [ -n "$MODEL" ] && { echo "$MODEL"; return 0; }
  gx "$LIVE" grok models 2>/dev/null | sed -n 's/^  - \([^ ]*\)$/\1/p' | grep -vx default | head -1
}
case_model() {
  local out pin md="$SCR/model"
  live_home || { verdict model "not measured — $WHY"; return 2; }
  pin=$(pick_model)
  [ -n "$pin" ] || { verdict model "not measured — no model other than the default is listed"; return 2; }
  echo "$pin" > "$EVIDENCE/model-pin.txt"
  rm -f "$LIVE/hook-log.jsonl" "$LIVE/hook-log.jsonl.blocked"
  : > "$LIVE/hook-log.jsonl.blocked"   # no Stop block in this session
  bg gx "$LIVE" timeout 600 grok -p 'Spawn the subagent probe:whoami with the prompt "go", wait for its answer, then end your turn with the word DONE.' \
    --output-format json --always-approve -m "$pin" > "$EVIDENCE/model-headless.json" 2> "$EVIDENCE/model-headless.err"
  echo $? > "$EVIDENCE/model-headless-exit.txt"
  cp "$LIVE/hook-log.jsonl" "$EVIDENCE/model-hook-log.jsonl" 2>/dev/null
  rm -f "$LIVE/hook-log.jsonl" "$LIVE/hook-log.jsonl.blocked"
  out=$(python3 -I - "$EVIDENCE/model-headless.json" "$EVIDENCE/model-hook-log.jsonl" "$LIVE/grok" "$pin" "$EVIDENCE" <<'PY2'
import json, os, sys
path, log, gh, pin, ev = sys.argv[1:6]
try:
    rows = [json.loads(l) for l in open(log)]
except OSError:
    print("ERR no hook logged"); sys.exit(0)
def sid(event):
    return next(((r["payload"] or {}).get("sessionId") for r in rows if r["event"] == event), None)
parent = sid("session_start")
# The model may spawn the agent more than once: every child that stopped is read, and
# the verdict stands on the ones with a turn in the parent's usage.json.
children = [c for c in ((r["payload"] or {}).get("sessionId") for r in rows
                        if r["event"] == "subagent_stop") if c]
if not children:
    print(f"ERR no subagent ran (exit {open(ev + '/model-headless-exit.txt').read().strip()})"); sys.exit(0)
def model(s):
    f = os.path.join(gh, "agent-host", "sessions", s or "-", "grok-session-model")
    try:
        m = open(f).read().strip()
    except OSError:
        return None
    open(os.path.join(ev, f"model-{'parent' if s == parent else 'child'}-session-model.txt"), "w").write(m + "\n")
    return m
pm = model(parent)
found = {}
uf = os.path.join(gh, "agent-host", "sessions", parent or "-", "usage.json")
try:
    u = json.load(open(uf))
    open(os.path.join(ev, "model-parent-usage.json"), "w").write(json.dumps(u, indent=1) + "\n")
    for turn in u.get("turns") or []:
        for c in children:
            if c in str(turn.get("turnId") or ""):
                found[c] = turn.get("primaryModelId")
except (OSError, ValueError):
    pass
try:
    keys = sorted(json.load(open(path)).get("modelUsage") or {})
except (OSError, ValueError):
    keys = []
if not pm or not found:
    print(f"ERR {'no grok-session-model for the parent session' if not pm else 'no turn of a child session in the parent usage.json'} ({len(children)} child(ren) stopped); modelUsage keys {keys}"); sys.exit(0)
cms = sorted(set(found.values()))
cm = cms[0] if len(cms) == 1 else "mixed: " + ", ".join(map(str, cms))
how = ("the parent's model (pinned, not the default)" if cm == pm == pin else
       "a model other than the parent's" if cm != pm else "the parent's model, which is not the pin")
print(f"OK parent pinned to {pin} ran on {pm}; the unpinned subagent ran on {cm} ({len(found)} of {len(children)} stopped child(ren) with a turn in the parent usage.json): {how}; modelUsage keys {keys}")
PY2
)
  case "$out" in
    OK*) verdict model "${out#OK }"; return 0 ;;
    *) verdict model "not measured — ${out#ERR }"; return 2 ;;
  esac
}
case_tokens() {
  local out
  live_home || { verdict tokens "not measured — $WHY"; return 2; }
  run_interactive || { verdict tokens "not measured — the interactive session did not reach its prompt"; return 2; }
  out=$(python3 -I - "$EVIDENCE/tokens-running.txt" "$EVIDENCE/tokens-ended.txt" "$EVIDENCE/usage-running.json" "$EVIDENCE/statusline-running.json" <<'PY2'
import json, sys
run, end, usage, sl = sys.argv[1:5]
try:
    cw = json.load(open(sl)).get("context_window") or {}
    live = (f"the status-line row's stdin carries context_tokens={cw.get('context_tokens')} of "
            f"context_window_size={cw.get('context_window_size')}")
except (OSError, ValueError, AttributeError):
    live = "the status-line row got no payload"
r = open(run).read().split(); e = open(end).read().split()
try:
    u = json.load(open(usage)); ukeys = sorted(u)[:8]
except (OSError, ValueError):
    u = None; ukeys = []
print(f"running session: {', '.join(r) or 'no file'}; after it ended: {', '.join(e) or 'no file'}; "
      f"`grok usage <id>` while running: {'JSON ' + str(ukeys) if u is not None else 'no answer'} "
      f"(session totals, not the window); {live}")
PY2
)
  if [ ! -s "$EVIDENCE/statusline-running.json" ] && [ ! -s "$EVIDENCE/tokens-running.txt" ]; then
    verdict tokens "not measured — no file named token use and the status-line row got no payload while the session ran"
    return 2
  fi
  verdict tokens "$out"
}

RC=0
for c in "${WANT[@]}"; do
  "case_$c"; r=$?
  [ "$r" -gt "$RC" ] && RC=$r
done
exit "$RC"
