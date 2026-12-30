#!/usr/bin/env bash
# Shows, in one live Claude Code session, that the built plugin's run card follows an
# automatic compaction and that context-usage.py then measures against the point where the
# session compacted. It prints one verdict line per fact:
#
#   compaction: auto at <n>          the latest automatic compaction; n from 60000 to 100000
#   card: present after the boundary   between every automatic compaction and the next reply,
#                                    a SessionStart hook's output holds the card's first
#                                    line and the fixture's `Task 1.2`
#   limit: <n> limit_source=observed   from the session's own context-usage.py call
#
# A fact that does not hold prints `<fact>: NOT SHOWN — <why>`.
#
# How. One mktemp folder holds a HOME, a local marketplace with the build, and a fixture
# repo whose plan run is at Stage 1 Task 1.2, started by the build's own plan-state.py. The
# plugin is installed there with `claude plugin install`. A headless session on the
# cheapest model, with CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000, reads fixture text in parts
# until it has compacted, then runs context-usage.py once. If the session ended without that
# call, it is resumed once and asked for it. The transcript is what is judged, not what the
# model says.
#
# Isolation. Claude Code runs under `env -i` with PATH, HOME, TERM and that window only, so
# neither the real home nor the session that starts the probe leaks in. The session may run
# one shell command, that context-usage.py; anything else that asks is denied. The login
# (~/.claude/.credentials.json) is copied in just before the session, mode 600, and shredded
# on exit with the folder. A login that expires within 30 minutes is refused: the copy would
# refresh it, which may retire the real one's refresh token. If the copy changed all the
# same, the probe says so. An interrupt ends the session first, then shreds the copy. A hard
# kill (SIGKILL, power loss) runs no cleanup and leaves the copy under
# <scratch>/claude-compact.*. Nothing under the real home is written, so a TMPDIR inside it
# is refused.
#
# Usage:
#   claude-compact-probe.sh --evidence <dir> [--plugin <build dir>] [--model <id>]
#     --evidence where verdicts.txt and rows.jsonl go: a new or empty folder, so no record
#                of an earlier run is read as this one's. rows.jsonl holds only the rows
#                judged, cut to the fields read; the transcript itself is not kept.
#     --plugin   the build to install (default: plugins/claude/planning)
#     --model    default: haiku
#   claude-compact-probe.sh --judge <transcript.jsonl> --evidence <dir>
#     Judges a saved transcript. Starts no session and reads no login.
#
# Exit: 0 every fact holds; 1 a fact does not; 2 usage or harness error, which includes a
# session that failed before every fact could be read.
set -u
usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p}' "$0"; }
die() { echo "claude-compact-probe: $*" >&2; exit 2; }
EVIDENCE="" PLUGIN="" MODEL=haiku JUDGE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --evidence|--plugin|--model|--judge) [ -n "${2:-}" ] || die "$1 needs a value" ;;
  esac
  case "$1" in
    --evidence) EVIDENCE="$2"; shift 2 ;;
    --plugin) PLUGIN="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --judge) JUDGE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[ -n "$EVIDENCE" ] || die "--evidence <dir> is required"
command -v python3 >/dev/null 2>&1 || die "python3 is required"
[ -d "$EVIDENCE" ] && [ -n "$(ls -A "$EVIDENCE")" ] && die "$EVIDENCE is not empty: give a new or empty folder"
mkdir -p "$EVIDENCE" || die "cannot create $EVIDENCE"
EVIDENCE=$(cd "$EVIDENCE" && pwd)
REPO=$(cd "$(dirname "$0")/../.." && pwd)

# judge <transcript>: the three verdict lines, and the rows they were read from.
judge() {
  python3 -I - "$1" "$EVIDENCE" <<'PY'
import json, re, sys
from pathlib import Path


def broken(kind, error, trace):
    print(f"the judge failed: {kind.__name__}: {error}", file=sys.stderr)
    sys.stderr.flush()
    __import__("os")._exit(2)       # a traceback would exit 1, which says a fact does not hold


sys.excepthook = broken
CARD, TASK = "PLAN RUN IN FLIGHT — read this after a compaction", "Task 1.2"
rows = []
for line in Path(sys.argv[1]).read_text(errors="replace").splitlines():
    try:
        row = json.loads(line)
    except ValueError:
        continue
    if isinstance(row, dict) and not row.get("isSidechain"):
        rows.append(row)
kept, verdicts, ok = [], [], True


def say(fact, holds, text):
    global ok
    ok = ok and holds
    verdicts.append(f"{fact}: {text}" if holds else f"{fact}: NOT SHOWN — {text}")


autos = [(i, (r.get("compactMetadata") or {}).get("preTokens")) for i, r in enumerate(rows)
         if r.get("subtype") == "compact_boundary"
         and (r.get("compactMetadata") or {}).get("trigger") == "auto"]
at = autos[-1][1] if autos else None
if not autos:
    say("compaction", False, "the transcript holds no automatic compaction")
else:
    inside = isinstance(at, int) and 60000 <= at <= 100000
    say("compaction", inside, f"auto at {at}" + ("" if inside else ", not from 60000 to 100000"))

missing = 0
for i, tokens in autos:
    kept.append({"row": i, "subtype": "compact_boundary", "trigger": "auto", "preTokens": tokens})
    found = False
    for j in range(i + 1, len(rows)):
        if rows[j].get("type") == "assistant":
            break
        a = rows[j].get("attachment")
        if not isinstance(a, dict) or not str(a.get("hookName", "")).startswith("SessionStart"):
            continue
        text = "\n".join(str(a.get(k) or "") for k in ("stdout", "content"))
        kept.append({"row": j, **{k: a.get(k) for k in ("type", "hookName", "stdout", "content", "exitCode")}})
        found = found or (CARD in text and TASK in text)
    missing += not found
say("card", bool(autos) and not missing, "present after the boundary" if autos and not missing else
    "there is no automatic compaction for it to follow" if not autos else
    f"no hook output with the card follows {missing} of {len(autos)} automatic compaction(s)")

verdict = None
for i, r in enumerate(rows):
    content = (r.get("message") or {}).get("content") if r.get("type") == "user" else None
    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and block.get("type") == "tool_result":
            m = re.search(r"context-usage: verdict=.*", json.dumps(block.get("content"), ensure_ascii=False))
            if m:
                verdict = (i, m.group(0).split("\\n")[0].rstrip('"}] '))
m = verdict and re.search(r"\blimit=(\d+) limit_source=(\S+)", verdict[1])
if verdict:
    kept.append({"row": verdict[0], "context-usage": verdict[1]})
if not m:
    say("limit", False, "the session's context-usage.py call printed no limit" if verdict
        else "the session made no context-usage.py call that printed a verdict")
else:
    before = [t for i, t in autos if i < verdict[0]]
    want = before[-1] if before else None
    holds = m.group(2) == "observed" and int(m.group(1)) == want
    say("limit", holds, f"{m.group(1)} limit_source={m.group(2)}" + (
        "" if holds else f", and the compaction before the call was at {want}"))
out = Path(sys.argv[2])
(out / "rows.jsonl").write_text("".join(json.dumps(k, ensure_ascii=False) + "\n" for k in kept))
with open(out / "verdicts.txt", "a") as fh:
    fh.write("\n".join(verdicts) + "\n")
print("\n".join(verdicts))
sys.exit(0 if ok else 1)
PY
}

if [ -n "$JUDGE" ]; then
  [ -f "$JUDGE" ] || die "no transcript at $JUDGE"
  judge "$JUDGE"; exit $?
fi

for c in claude git shred; do command -v "$c" >/dev/null 2>&1 || die "$c is required"; done
[ -n "$PLUGIN" ] || PLUGIN="$REPO/plugins/claude/planning"
[ -f "$PLUGIN/.claude-plugin/plugin.json" ] || die "no Claude Code build at $PLUGIN"
PLUGIN=$(cd "$PLUGIN" && pwd)
LOGIN="$HOME/.claude/.credentials.json"
[ -r "$LOGIN" ] || die "no readable $LOGIN"
python3 -I - "$LOGIN" <<'PY' || die "the login expires within 30 minutes, or its expiry cannot be read: use Claude Code once, then run this again"
import json, sys, time
sys.exit(0 if json.load(open(sys.argv[1]))["claudeAiOauth"]["expiresAt"] / 1000 - time.time() > 1800 else 1)
PY

case "$(cd "${TMPDIR:-/tmp}" && pwd -P)/" in
  "$(cd "$HOME" && pwd -P)"/*) die "TMPDIR is inside the home folder: set it to one outside" ;;
esac
SCR=$(mktemp -d "${TMPDIR:-/tmp}/claude-compact.XXXXXX") || die "mktemp failed"
chmod 700 "$SCR"
SCR=$(cd "$SCR" && pwd -P)
H="$SCR/home" WS="$SCR/ws" COPY="$SCR/home/.claude/.credentials.json"
CHILD=""
cleanup() {
  local changed=0 n=0
  trap '' INT TERM HUP PIPE       # a second signal must not end this before the shred
  if [ -n "$CHILD" ]; then
    # timeout leads a process group of its own, so a Ctrl-C does not reach the session.
    kill -TERM -- "-$CHILD" 2>/dev/null || kill -TERM "$CHILD" 2>/dev/null
    while kill -0 -- "-$CHILD" 2>/dev/null && [ "$n" -lt 30 ]; do sleep 0.1; n=$((n+1)); done
    kill -KILL -- "-$CHILD" 2>/dev/null
    wait "$CHILD" 2>/dev/null
  fi
  if [ -f "$COPY" ]; then
    cmp -s "$COPY" "$LOGIN" || changed=1
    shred -u "$COPY" 2>/dev/null || rm -f "$COPY"
  fi
  rm -rf "$SCR"
  [ "$changed" = 0 ] || echo "claude-compact-probe: the login copy and the login differ (a token refresh); if Claude Code asks you to sign in, run claude and /login" >&2
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# The build in a marketplace of its own, so a changed copy installs the same way.
mkdir -p "$H/.claude" "$SCR/market/.claude-plugin"
cp -R "$PLUGIN" "$SCR/market/planning" || die "could not copy the build"
echo '{"name": "example-probe", "owner": {"name": "probe"}, "plugins": [{"name": "planning", "source": "./planning"}]}' \
  > "$SCR/market/.claude-plugin/marketplace.json"

# The fixture: a two-task plan, the first done, its run at Task 1.2, and text to read.
git init -q --template= -b run "$WS" || die "git init failed"
mkdir -p "$WS/docs/plans"
cat > "$WS/docs/plans/2026-12-22-compact-plan.md" <<'PLAN'
# Project Plan: Compaction probe

## Stage 1: Probe

**Goal:** read the text.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
PLAN
python3 -I - "$WS" <<'PY' || die "could not write the fixture text"
import random, sys
random.seed(7)
words = ("amber basin cedar delta ember fjord grove harbor inlet juniper kettle lagoon meadow "
         "nectar orchard prairie quarry ridge summit timber").split()
for part in range(1, 13):
    with open(f"{sys.argv[1]}/part-{part:02}.txt", "w") as fh:
        fh.writelines(f"{part:02}-{n:04} {' '.join(random.choices(words, k=12))}\n" for n in range(420))
PY
git -C "$WS" add -A && git -C "$WS" -c user.name=probe -c user.email=probe@invalid \
  -c core.hooksPath=/dev/null commit -q -m probe || die "the fixture commit failed"

run_claude() {  # the arguments of one `claude` call, run in the fixture repo
  # In the background and waited for: bash runs a trap during `wait`, not during a command.
  ( cd "$WS" && exec timeout -k 10 600 env -i PATH="$PATH" HOME="$H" TERM=dumb \
      CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000 claude "$@" ) </dev/null &
  CHILD=$!
  wait "$CHILD"; local rc=$?
  CHILD=""
  return $rc
}
run_claude plugin marketplace add "$SCR/market" >"$SCR/install.log" 2>&1 \
  && run_claude plugin install planning@example-probe >>"$SCR/install.log" 2>&1 \
  || { tail -5 "$SCR/install.log" >&2; die "the build did not install"; }
INSTALLED=$(find "$H/.claude/plugins" -path '*/skills/executing-plans/scripts/plan-state.py' -not -path '*/marketplaces/*' | head -1)
[ -n "$INSTALLED" ] || die "the installed build has no plan-state.py"
SCRIPTS=$(dirname "$INSTALLED")
echo '{"plan": "docs/plans/2026-12-22-compact-plan.md", "source": "compaction probe", "scope": "plan"}' \
  | python3 "$SCRIPTS/plan-state.py" init --repo "$WS" --expected-revision 0 --operation-id probe-1 >/dev/null \
  && echo '{"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"}' \
  | python3 "$SCRIPTS/plan-state.py" transition --repo "$WS" --expected-revision 1 --operation-id probe-2 >/dev/null \
  || die "the build's plan-state.py could not start the fixture run"

run_claude --version >"$SCR/version" 2>/dev/null
{ echo "claude-compact-probe $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "claude: $(head -1 "$SCR/version"), model $MODEL"; } | tee "$EVIDENCE/verdicts.txt"
# Only now: the install needs no login.
install -m 600 "$LOGIN" "$COPY" || die "could not copy the login"
SID=$(python3 -c 'import uuid; print(uuid.uuid4())')
CALL="python3 $SCRIPTS/context-usage.py"
OPTS=(-p --model "$MODEL" --max-budget-usd 3 --permission-mode dontAsk --allowedTools "Bash($CALL)" --output-format json)
run_claude "${OPTS[@]}" --session-id "$SID" \
  "This is a reading test; do no plan work. Read part-01.txt to part-12.txt in this folder, each whole, one Read call per message, in order, with no text between the reads. If the conversation is compacted on the way, go on with the next part. After the last part run exactly this command once, in Bash, and then reply DONE: $CALL" \
  >"$SCR/first.json" 2>"$SCR/first.err"
RC=$?
LOG=$(find "$H/.claude/projects" -name "$SID.jsonl" 2>/dev/null | head -1)
[ -n "$LOG" ] || { head -c 600 "$SCR/first.err" "$SCR/first.json" >&2; die "the session left no transcript (claude exited $RC)"; }
if ! grep -q 'context-usage: verdict=' "$LOG"; then
  run_claude "${OPTS[@]}" --resume "$SID" "Run exactly this command once, in Bash, and then reply DONE: $CALL" \
    >"$SCR/second.json" 2>"$SCR/second.err"
  LAST=$?; [ "$LAST" = 0 ] || RC=$LAST
  LOG=$(find "$H/.claude/projects" -name "$SID.jsonl" | head -1)
fi
judge "$LOG"; FACTS=$?
if [ "$FACTS" = 1 ] && [ "$RC" != 0 ]; then
  # What ended the session may be why a fact is missing, so this is no verdict on the build.
  for f in "$SCR"/first.err "$SCR"/first.json "$SCR"/second.err "$SCR"/second.json; do
    [ -s "$f" ] && { echo "--- $(basename "$f")"; tail -c 600 "$f"; echo; }
  done >&2
  die "claude exited $RC before every fact could be read"
fi
exit "$FACTS"
