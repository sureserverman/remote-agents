#!/usr/bin/env bash
# Measures how OpenCode 2 loads and runs this repo's OpenCode package, in a throwaway HOME.
# The cases:
#
#   load  The built package is copied into the throwaway HOME and named by its folder in
#         the global config's `plugins` array. A private `opencode serve` starts on a free
#         port of its own, with a random password, and the probe reads OpenCode's own
#         lists through it: plugins, skills, agents and commands. They are compared with
#         the package's folders: every skills/<name>/SKILL.md, agents/<name>.md and
#         commands/<name>.md must be listed, the plugin `staged-planning` must be active,
#         no agent of the package may carry a model, and the server log must hold no line
#         of the plugin's own (a file it skipped, could not read, or saw replaced): the
#         throwaway HOME has no copies of the user's to collide with. The log is read 5 s
#         after the lists are complete, past the plugin's delayed check (3 s).
#
#   skill-load  LIVE. One session is asked to load the executing-plans skill, and the
#         probe reads what the `skill` tool returned from the session store. It holds when the
#         text is whole and not marked truncated. Prints
#         `skill-load: <chars returned> of <file bytes>, truncated: <bool>`.
#
#   reviewer-shell  LIVE. One session sends code-reviewer over a small commit, and the probe
#         reads the reviewer's shell calls. It holds when the reviewer read the change with
#         `git -C <path> diff` or `show`, returned a verdict, had no command refused that the
#         package's read-only hook calls a read, and ran none that it does not; and the
#         repository is unchanged. A second session, under the reviewer's list and hooks but told
#         to try them, runs one read and has two writes and an `export` refused. Other refused
#         commands are printed and do not fail it. A session that started no reviewer, or whose
#         reviewer never read the change with `git -C`, shows nothing either way, so another is
#         asked, at most twice.
#
#   compaction-card  LIVE. One session writes the state of a plan run, then reads text files
#         with `compaction.buffer` at "97%", so that OpenCode soon compacts it by itself. It
#         holds when the run card follows every compaction and comes before the session's next
#         answer, context-usage.py takes its limit from a compaction, and the idle hook, off by
#         OPENCODE_PLAN_CONTINUE=0, continues nothing though the run is in flight. Prints
#         `compaction: <reason>`, `card: …` and `limit_source=…`, and the idle hook's count.
#
# A LIVE case runs opencode-live-probe.py: a short session on one cheap model, with only that
# model's provider copied from your login into the throwaway HOME and shredded afterwards. It
# spends that model's tokens, so it runs only when named.
#
# `load` takes no login and no model: nothing is prompted. The lists are read until they hold every
# expected name or the wait runs out, as the plugin registers its parts just after the
# server starts answering.
#
# Isolation. The server runs under env -i with only PATH, HOME and its password, from a
# git workspace inside the throwaway HOME. It is stopped and the HOME removed on exit.
# Evidence paths show the throwaway HOME as $HOME.
#
# Usage:
#   opencode-probe.sh --case <name> [--case …] --evidence <dir> [--package <dir>]
#                     [--without-skill <name>] [--model <provider/model>]
#       --package        the built package to load (default: this repo's packages/opencode)
#       --without-skill  remove that skill folder from the installed copy only, so the
#                        probe can be seen to notice a skill OpenCode does not list
#       --model          the live cases' model (default: the idle probe's)
#       `load` writes version.txt, load.txt and serve-log.txt to <dir> and prints the
#       measured result as YAML on stdout; a live case writes <case>.txt and prints it.
#
# Exit: 0 every case holds; 1 one does not (`load`: something the package ships is not listed,
# an agent carries a model, or the plugin is not active); 2 usage or harness error.
set -u

usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p}' "$0"; }
die() { echo "opencode-probe: $*" >&2; exit 2; }

HERE="$(cd "$(dirname "$0")" && pwd)"
PKG="$HERE/../../packages/opencode" EVIDENCE="" WITHOUT="" MODEL="" CASES=()
while [ $# -gt 0 ]; do
  case "$1" in
    --case) CASES+=("${2:-}"); shift 2 ;;
    --evidence) EVIDENCE="${2:-}"; shift 2 ;;
    --package) PKG="${2:-}"; shift 2 ;;
    --without-skill) WITHOUT="${2:-}"; shift 2 ;;
    --model) MODEL="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[ -n "$EVIDENCE" ] || die "--evidence is required"
[ ${#CASES[@]} -gt 0 ] || CASES=(load)
LOAD="" LIVE=()
for c in "${CASES[@]}"; do
  case "$c" in
    load) LOAD=1 ;;
    skill-load|reviewer-shell|compaction-card) LIVE+=(--case "$c") ;;
    *) die "unknown case: $c (load, skill-load, reviewer-shell, compaction-card)" ;;
  esac
done
command -v python3 >/dev/null 2>&1 || die "python3 is required"
command -v opencode >/dev/null 2>&1 || die "opencode is not on PATH"
command -v setsid >/dev/null 2>&1 || die "setsid is required"
[ -f "$PKG/package.json" ] && [ -f "$PKG/src/index.ts" ] || die "no built package at $PKG"
PKG="$(cd "$PKG" && pwd)"
if [ -n "$WITHOUT" ]; then
  case "$WITHOUT" in */*|.*|"") die "--without-skill takes a skill folder name" ;; esac
  [ -d "$PKG/skills/$WITHOUT" ] || die "the package has no skill $WITHOUT"
fi
mkdir -p "$EVIDENCE" || die "cannot create $EVIDENCE"
EVIDENCE="$(cd "$EVIDENCE" && pwd)"

live=0
if [ ${#LIVE[@]} -gt 0 ]; then
  [ -z "$WITHOUT" ] || die "--without-skill goes with the load case only"
  python3 "$HERE/opencode-live-probe.py" "${LIVE[@]}" --package "$PKG" --evidence "$EVIDENCE" \
    ${MODEL:+--model "$MODEL"}
  live=$?
fi
[ -n "$LOAD" ] || exit "$live"

T="" SERVER=""
cleanup() {
  if [ -n "$SERVER" ]; then kill "$SERVER" 2>/dev/null; wait "$SERVER" 2>/dev/null; fi
  [ -n "$T" ] && rm -rf "$T"
}
trap cleanup EXIT
trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM

T="$(mktemp -d)" || die "mktemp failed"
mkdir -p "$T/.config/opencode" "$T/work"
git init -q --template= "$T/work" || die "git init failed"
# The installed copy: the package as it ships (its suite left out).
mkdir "$T/pkg" && (cd "$PKG" && tar --exclude=./test -cf - .) | (cd "$T/pkg" && tar -xf -) \
  || die "cannot copy the package"
[ -z "$WITHOUT" ] || rm -rf "${T:?}/pkg/skills/$WITHOUT"
printf '{"$schema":"https://opencode.ai/config.json","plugins":["%s/pkg"]}\n' "$T" \
  > "$T/.config/opencode/opencode.json"

mask() { sed "s#$T#\$HOME#g"; }

env -i PATH="$PATH" HOME="$T" opencode --version > "$EVIDENCE/version.txt" 2>&1 \
  || die "opencode --version failed"
echo "probe_date: $(date +%F)" >> "$EVIDENCE/version.txt"

PORT="$(python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')" \
  || die "no free port"
PASSWORD="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
# Its own session: on shutdown the server signals its whole process group, which would
# otherwise include this script.
( cd "$T/work" && exec setsid env -i PATH="$PATH" HOME="$T" OPENCODE_SERVER_PASSWORD="$PASSWORD" \
    opencode serve --hostname 127.0.0.1 --port "$PORT" --print-logs ) > "$T/serve.log" 2>&1 &
SERVER=$!

PROBE_PASSWORD="$PASSWORD" python3 -I - "$PORT" "$T/work" "$PKG" "$EVIDENCE/load.txt" "$SERVER" "$T/serve.log" <<'PY'
import base64, json, os, sys, time, urllib.error, urllib.parse, urllib.request

port, work, pkg, out, server, log = sys.argv[1:7]
auth = "Basic " + base64.b64encode(f"opencode:{os.environ['PROBE_PASSWORD']}".encode()).decode()
loc = urllib.parse.quote(work, safe="")

def get(path):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/{path}?location%5Bdirectory%5D={loc}",
                                 headers={"Authorization": auth})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)

def alive():
    try:
        os.kill(int(server), 0)
        return True
    except OSError:
        return False

def harness(msg):
    print(f"opencode-probe: {msg}", file=sys.stderr)
    sys.exit(2)

deadline = time.time() + 60
while True:
    try:
        get("info"); break
    except (urllib.error.URLError, OSError, ValueError):
        if not alive():
            harness("the server exited before answering; see serve-log.txt")
        if time.time() > deadline:
            harness("the server did not answer within 60 s")
        time.sleep(0.5)

def names(d, ext):
    return sorted(n[:-len(ext)] for n in os.listdir(d) if n.endswith(ext)) if os.path.isdir(d) else []

want = {
    "skill": sorted(n for n in os.listdir(os.path.join(pkg, "skills"))
                    if os.path.isfile(os.path.join(pkg, "skills", n, "SKILL.md"))),
    "agent": names(os.path.join(pkg, "agents"), ".md"),
    "command": names(os.path.join(pkg, "commands"), ".md"),
}

def snapshot():
    got = {}
    for kind in ("plugin", "skill", "agent", "command"):
        got[kind] = get(kind).get("data", [])
    return got

def ids(items):
    return {x.get("id") or x.get("name") for x in items}

def missing(got):
    return {k: sorted(set(v) - ids(got[k])) for k, v in want.items()}

deadline = time.time() + 30
while True:
    got = snapshot()
    if not any(missing(got).values()) or time.time() > deadline:
        break
    time.sleep(1)

plugin = next((p for p in got["plugin"] if p.get("id") == "staged-planning"), None)
gone = missing(got)
pinned = sorted(a["id"] for a in got["agent"] if a.get("id") in want["agent"] and a.get("model"))
active = bool(plugin) and (plugin.get("state") or {}).get("status") == "active"
time.sleep(5)
try:
    with open(log, encoding="utf-8", errors="replace") as fh:
        said = [l.rstrip("\n") for l in fh if l.startswith("opencode-staged-planning:")]
except OSError:
    harness("cannot read the server log")
ok = active and not any(gone.values()) and not pinned and not said

with open(out, "w") as f:
    f.write(f"plugin: {json.dumps(plugin)}\n")
    for k in ("skill", "agent", "command"):
        f.write(f"{k}s shipped ({len(want[k])}): {' '.join(want[k])}\n")
        f.write(f"{k}s listed by OpenCode ({len(got[k])}): {' '.join(sorted(map(str, ids(got[k]))))}\n")
        f.write(f"{k}s missing: {' '.join(gone[k]) or 'none'}\n")
    f.write(f"agents with a model: {' '.join(pinned) or 'none'}\n")
    f.write(f"plugin log lines ({len(said)}):\n" + "".join(f"  {l}\n" for l in said))
    f.write(f"verdict: {'loaded' if ok else 'NOT LOADED'}\n")

def flow(xs):
    return "[" + ", ".join(xs) + "]"

print("load:")
print(f"  plugin_active: {str(active).lower()}")
for k in ("skill", "agent", "command"):
    print(f"  {k}s: {{shipped: {len(want[k])}, missing: {flow(gone[k])}}}")
print(f"  agents_with_model: {flow(pinned)}")
print(f"  plugin_log_lines: {len(said)}")
sys.exit(0 if ok else 1)
PY
status=$?
mask < "$T/serve.log" | grep -v 'message="Sent HTTP response"' > "$EVIDENCE/serve-log.txt" || true
sed -i "s#$T#\$HOME#g" "$EVIDENCE/load.txt" 2>/dev/null || true
[ "$status" -ge "$live" ] || status=$live
exit "$status"
