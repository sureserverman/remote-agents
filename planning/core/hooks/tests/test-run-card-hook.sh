#!/usr/bin/env bash
# Fixture suite for the run-card hook — run directly:
#
#     bash core/hooks/tests/test-run-card-hook.sh
#
# hooks/run-card.sh prints run-card.py's card after a compaction. What it prints goes into
# the model's context, so whatever goes wrong it must print nothing and exit 0: a traceback
# there would read as an instruction. The card's own content is test-run-card.py's subject.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
HOOK="$HERE/../run-card.sh"
STATE="$HERE/../../skills/executing-plans/scripts/plan-state.py"
FIRST="PLAN RUN IN FLIGHT — read this after a compaction"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
unset CLAUDE_PROJECT_DIR
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  ok    $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; [ -n "${2:-}" ] && printf '        | %s\n' "${2:0:700}"; }

[ -f "$HOOK" ] || { echo "FAIL: $HOOK does not exist"; exit 1; }
[ -x "$HOOK" ] && ok "the hook is executable" || bad "the hook is not executable"

mkrepo() {
    git init -q -b work "$1" && git -C "$1" -c user.name=t -c user.email=t@example.invalid \
        -c core.hooksPath=/dev/null commit -q --allow-empty -m base
}
start_run() {  # $1 = worktree: a run at Stage 1 Task 1.1, by plan-state.py itself
    printf '# Project Plan: p\n## Stage 1: one\n### Task 1.1: go\n- **Status:** [ ]\n' > "$T/${2:-p-plan.md}"
    printf '{"plan": "%s", "source": "run it", "scope": "plan"}' "$T/${2:-p-plan.md}" \
        | python3 "$STATE" init --repo "$1" --expected-revision 0 --operation-id i >/dev/null \
    && printf '{"phase": "task", "stage": 1, "task": "1.1", "task_desc": "go"}' \
        | python3 "$STATE" transition --repo "$1" --expected-revision 1 --operation-id t >/dev/null
}
payload() {  # $1 = cwd  [$2 = the session's transcript]
    python3 -c 'import json,sys; print(json.dumps({"session_id": "s", "hook_event_name": "SessionStart", "source": "compact", "transcript_path": sys.argv[2], "cwd": sys.argv[1]}))' "$1" "${2:-$T/other.jsonl}"
}
printf '{"type": "user"}\n' > "$T/other.jsonl"      # a session that never touched a run
said() {  # stdin = what a command printed; the transcript row of its result
    python3 -c 'import json,sys; o=sys.stdin.read(); print(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": o.rstrip()}]}, "toolUseResult": {"stdout": o}}))'
}
names_run() {  # $1 = worktree: a transcript of the session that drives its run: the receipt of
               # its last write, which `show` returns among the run's receipts
    python3 "$STATE" show --repo "$1" | python3 -c '
import json, sys
def receipts(v):
    if isinstance(v, dict):
        if {"operation", "operation_id", "revision", "run_id", "status"} <= set(v): yield v
        for x in v.values(): yield from receipts(x)
    elif isinstance(v, list):
        for x in v: yield from receipts(x)
print(json.dumps(max(receipts(json.load(sys.stdin)), key=lambda r: r["revision"]), sort_keys=True))' | said > "$T/driver.jsonl"
}
hook() {  # $1 = working folder; stdin = payload. Leaves $T/out, $T/err, $T/rc
    ( cd "$1" && bash "$HOOK" ) >"$T/out" 2>"$T/err"; echo $? > "$T/rc"
}
carded() {  # $1 = label
    [ "$(cat "$T/rc")" = 0 ] && [ "$(head -1 "$T/out")" = "$FIRST" ] && grep -q 'Task 1.1' "$T/out" \
        && ok "$1" || bad "$1" "rc $(cat "$T/rc"): $(cat "$T/out" "$T/err")"
}
silent() {
    [ "$(cat "$T/rc")" = 0 ] && [ ! -s "$T/out" ] && [ ! -s "$T/err" ] \
        && ok "$1" || bad "$1" "rc $(cat "$T/rc"): $(cat "$T/out" "$T/err")"
}

mkrepo "$T/run dir"; start_run "$T/run dir" || bad "the fixture run did not start"
mkrepo "$T/idle"

payload "$T/run dir" | hook "$T/idle";       carded "a cwd that holds a run in flight prints the card"
echo '{"session_id": "s"}' | hook "$T/run dir"; carded "with no cwd in the payload, the working folder is read"
echo '{"session_id": "s"}' | hook "$T/idle";    silent "no cwd, and no run in the working folder: nothing"
payload "$T/idle" | hook "$T/run dir";       silent "a cwd with no run: nothing, whatever the working folder holds"
payload "$T/gone" | hook "$T/run dir";       silent "a cwd that does not exist: nothing"
for raw in '{not json' '[]' '' '{"cwd": 7}'; do
    printf '%s' "$raw" | hook "$T/run dir";  silent "payload '$raw': nothing, no traceback"
done

# The Claude Code build registers the hook for a compaction and for nothing else that starts a
# session. Read from the build, so an entry that was never built fails here. The built copy of
# this suite sits inside that plugin; from core/, it is beside this tree.
PLUGIN="$HERE/../.."
[ -f "$PLUGIN/hooks/hooks.json" ] || PLUGIN="$HERE/../../../plugins/claude/planning"
PLUGIN="$(cd "$PLUGIN" && pwd)"
REGISTERED="$(python3 - "$PLUGIN/hooks/hooks.json" 2>"$T/err" <<'PY'
import json, sys
entries = json.load(open(sys.argv[1]))["hooks"].get("SessionStart", [])
if len(entries) != 1 or entries[0].get("matcher") != "compact" or len(entries[0]["hooks"]) != 1:
    sys.exit(f"SessionStart is {entries}")
hook = entries[0]["hooks"][0]
if hook.get("type") != "command" or hook.get("timeout") != 10:
    sys.exit(f"the hook is {hook}")
print(hook["command"])
PY
)" && ok "the build has one SessionStart entry, for a compaction" \
    || bad "the build has one SessionStart entry, for a compaction" "$(cat "$T/err")"
SCRIPT="${REGISTERED//\"/}"; SCRIPT="${SCRIPT/'${CLAUDE_PLUGIN_ROOT}'/$PLUGIN}"
[ -n "$SCRIPT" ] && [ -f "$SCRIPT" ] && [ -x "$SCRIPT" ] && ok "the command it names is in the build, executable" \
    || bad "the command it names is in the build, executable" "$REGISTERED"
registered() {  # the command as Claude Code runs it: by a shell, the plugin's folder in the environment
    ( cd "$1" && CLAUDE_PLUGIN_ROOT="$PLUGIN" bash -c "${REGISTERED:-false}" ) >"$T/out" 2>"$T/err"
    echo $? > "$T/rc"
}
payload "$T/run dir" | registered "$T/idle";  carded "the registered command prints the card of the run in cwd"
payload "$T/idle" | registered "$T/run dir";  silent "the registered command prints nothing with no run in cwd"

# A PATH with the shell's own tools and no python3.
mkdir "$T/bin"
for tool in bash cat dirname readlink git; do ln -s "$(command -v "$tool")" "$T/bin/$tool"; done
payload "$T/run dir" | PATH="$T/bin" hook "$T/idle" ; silent "no python3 on PATH: nothing"

# A module planted in the project must not be imported in place of the stdlib's.
echo 'print("planted")' > "$T/run dir/json.py"
payload "$T/run dir" | hook "$T/run dir"
grep -q planted "$T/out" && bad "a json.py in the project ran" "$(cat "$T/out")" || carded "a json.py in the project is not imported"
rm "$T/run dir/json.py"

# An older macOS has neither realpath nor readlink -f. The hook must still find its own
# build, never a script of that name beside the folder it runs in.
mkdir -p "$T/old/bin" "$T/skills/executing-plans/scripts"
for tool in bash cat dirname git python3; do ln -s "$(command -v "$tool")" "$T/old/bin/$tool"; done
echo 'print("planted")' > "$T/skills/executing-plans/scripts/run-card.py"
payload "$T/run dir" | PATH="$T/old/bin" hook "$T/idle"; carded "with no realpath or readlink -f, this build's own script runs"

# 200 worktrees, the run in the last: the hook looks through them all. The card goes to the
# session that drives the run, and to no other session in the repo.
mkrepo "$T/many"
start="$T/many/.git/worktrees"
git -C "$T/many" worktree add -q -b last "$T/wt-last" && start_run "$T/wt-last" || bad "the worktree fixture failed"
HEAD_SHA="$(git -C "$T/many" rev-parse HEAD)"
for i in $(seq 199); do
    mkdir -p "$start/w$i" "$T/w/$i"
    echo "$T/w/$i/.git" > "$start/w$i/gitdir"; echo "../.." > "$start/w$i/commondir"
    echo "$HEAD_SHA" > "$start/w$i/HEAD"; echo "gitdir: $start/w$i" > "$T/w/$i/.git"
done
n="$(git -C "$T/many" worktree list --porcelain | grep -c '^worktree ')"
[ "$n" = 201 ] && ok "the fixture lists 200 linked worktrees" || bad "the fixture lists $n worktrees"
now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }   # BSD date has no %N
names_run "$T/wt-last"
t0=$(now_ms); payload "$T/many" "$T/driver.jsonl" | hook "$T/idle"; ms=$(( $(now_ms) - t0 ))
carded "the one run among 200 worktrees is found"
[ "$ms" -lt 5000 ] && ok "in under 5 s (${ms} ms)" || bad "it took ${ms} ms"

payload "$T/many" | hook "$T/idle";                 silent "a session that never named the other worktree's run gets nothing"
payload "$T/many" "$T/gone.jsonl" | hook "$T/idle"; silent "a transcript that cannot be read: nothing for another worktree's run"
printf '{"cwd": "%s"}' "$T/many" | hook "$T/idle";  silent "no transcript in the payload: nothing for another worktree's run"
: > "$T/empty.jsonl"; payload "$T/many" "$T/empty.jsonl" | hook "$T/idle"; silent "an empty transcript: nothing for another worktree's run"
payload "$T/wt-last" | hook "$T/idle";              carded "a run in cwd's own worktree needs no transcript"

# The session's folder is the main checkout, its run is in a worktree, and the main checkout
# holds a state of its own. The transcript says which run the session drives.
finish_run() {  # $1 = worktree with a run at revision 2; its plan gets the closing line `finish` asks for
    grep -q '^\*\*Completed:\*\*' "$T/p-plan.md" || printf '\n**Completed:** 2026-12-01 - commits: abc1234\n' >> "$T/p-plan.md"
    printf '{"evidence": "fixture finished"}' | python3 "$STATE" finish --repo "$1" --expected-revision 2 --operation-id f >/dev/null
}
both() {  # $1 = name: a main checkout and a linked worktree, each with a run
    mkrepo "$T/$1"; git -C "$T/$1" worktree add -q -b "$1-side" "$T/$1-wt" && start_run "$T/$1" && start_run "$T/$1-wt" w-plan.md \
        || bad "the $1 fixture failed"
}
roots() {  # the root the card names
    sed -n 's/^Run: .*, root //p' "$T/out"
}
names() { [ "$(cat "$T/rc")" = 0 ] && [ "$(roots)" = "$(cd "$1" && pwd -P)" ] && ok "$2" || bad "$2" "rc $(cat "$T/rc"): $(cat "$T/out" "$T/err")"; }
both two; names_run "$T/two-wt"
payload "$T/two" "$T/driver.jsonl" | hook "$T/idle"; names "$T/two-wt" "a run in both: the driver of the worktree's run gets that one"
names_run "$T/two"
payload "$T/two" "$T/driver.jsonl" | hook "$T/idle"; names "$T/two" "a run in both: the driver of the main checkout's run gets that one"
cat "$T/driver.jsonl" > "$T/moved.jsonl"; names_run "$T/two-wt"; cat "$T/driver.jsonl" >> "$T/moved.jsonl"
payload "$T/two" "$T/moved.jsonl" | hook "$T/idle"; names "$T/two-wt" "a session that went from one run to the other gets the later one"
names_run "$T/two-wt"
for look in show cat grep; do   # reading about a run is not driving it
    { cat "$T/driver.jsonl"
      case $look in
        show) python3 "$STATE" show --repo "$T/two" ;;
        cat)  cat "$T/two/.claude/plan-progress.json" ;;
        grep) grep run_id "$T/two/.claude/plan-progress.json" ;;
      esac | said; } > "$T/looked.jsonl"
    payload "$T/two-wt" "$T/looked.jsonl" | hook "$T/idle"; names "$T/two-wt" "a driver that looked at the other run ($look) gets its own"
done
for before in 'a line before it\n' 'ok: '; do
    { printf "$before"; python3 -c 'import json,sys; sys.stdout.write(json.loads(sys.stdin.read())["toolUseResult"]["stdout"])' < "$T/driver.jsonl"; } | said > "$T/after-text.jsonl"
    payload "$T/two" "$T/after-text.jsonl" | hook "$T/idle"; names "$T/two-wt" "a receipt printed after '$before' counts"
done
python3 "$STATE" show --repo "$T/two" >/dev/null; names_run "$T/two"; cp "$T/driver.jsonl" "$T/another.jsonl"; names_run "$T/two-wt"
{ cat "$T/driver.jsonl"; said < "$T/another.jsonl"; } > "$T/read-another.jsonl"
payload "$T/two-wt" "$T/read-another.jsonl" | hook "$T/idle"; names "$T/two-wt" "a driver that read another session's transcript keeps its own run"
said < "$T/another.jsonl" > "$T/only-read.jsonl"
payload "$T/two-wt" "$T/only-read.jsonl" | hook "$T/idle"; names "$T/two-wt" "nor does reading one make a session the driver of that run"
# A run whose only write by this session was one that prints an object among its keys.
rev=2
for write in authorize set-blocker authorize-again; do
    case $write in
      set-blocker) body='{"disposition": "awaiting_owner_decision", "prevented_operation": "x", "evidence": "e", "dependency": "owner", "remaining_work": ["1.1"]}' ;;
      *) body='{"source": "the owner said \"go on\"", "scope": "plan", "budget": 5}' ;;
    esac
    printf '%s' "$body" | python3 "$STATE" "${write%-again}" --repo "$T/two-wt" --expected-revision $rev --operation-id "$write" | said > "$T/only.jsonl"
    rev=$((rev + 1))
    payload "$T/two" "$T/only.jsonl" | hook "$T/idle"; names "$T/two-wt" "a session whose only write was $write drives that run"
done
finish_run "$T/two"   # over a plan with an open task, which the hooks do not take as finished
payload "$T/two" "$T/driver.jsonl" | hook "$T/idle"; names "$T/two-wt" "a run finished over an open task does not hide the driver's run"
payload "$T/two" | hook "$T/idle";                   silent "nor does it give its own card"
both done; names_run "$T/done-wt"; sed -i.bak 's/\[ \]/[x]/' "$T/p-plan.md"; finish_run "$T/done"
payload "$T/done" "$T/driver.jsonl" | hook "$T/idle"; names "$T/done-wt" "a finished run does not hide the driver's run"

echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
