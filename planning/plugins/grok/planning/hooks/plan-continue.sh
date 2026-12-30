#!/usr/bin/env bash
# plan-continue.sh — Grok Build `Stop` hook that refuses a turn ending on a promise
# while a plan is in flight. The Grok fork of the plugin's plan-continue.sh.
#
# WHAT IT DOES. As on Claude Code: a Stop hook may return {"decision":"block","reason":…},
# which keeps the turn going and hands `reason` to the model, and this one returns it only
# when the session opted in and .claude/plan-progress.json holds one of these:
#   * an owned run still working or repairing, whatever the last message says;
#   * a finished one with only its master's close-out left, unless the message carries
#     `ACTION NEEDED`;
#   * a legacy state in phase preflight/task/gate, when the message matches the shared
#     classifier's PROMISE or ASK and not its WAIT or `ACTION NEEDED:`.
#
# WHAT DIFFERS ON GROK, AND WHY (measured by scripts/probes/grok-probe.sh, grok 2.0.15):
#   * The last message. Grok's Stop input carries it as `last_assistant_message` (clipped
#     at 32,768 characters). Its `transcript_path` names an agent-transcripts/*.jsonl
#     file in Grok's own format, which this hook does not read.
#   * Once per turn. A block continues the same turn, and the next Stop of that turn
#     carries `stop_hook_active: true`; this hook then lets the turn end, so one promise
#     costs one continuation and never reaches Grok's own cap of 8 per turn.
#   * The session-end Stop. Ending a session sends one more Stop with `reason`
#     `shutdown` (or `channel_closed`). That is no turn's end, and it must not count
#     against the no-progress guard, so only a `reason` of `end_turn` is read.
#
# OPT-IN PER SESSION: GROK_PLAN_CONTINUE=1 in the environment Grok was started with.
# GROK_PLAN_CONTINUE_MAX caps continuations with no movement (default 3).
#
# IT FAILS OPEN, ALWAYS. No state file, unparseable JSON, a missing classifier module,
# garbage or stale timestamps: every one allows the stop. `set -e` is deliberately NOT
# used and every exit is 0.

set -uo pipefail

PAYLOAD="$(cat)"

# Opt-in, checked before anything else can go wrong.
if [[ "${GROK_PLAN_CONTINUE:-0}" != "1" ]]; then
    exit 0
fi

# The payload never goes in argv: /proc/<pid>/cmdline is world-readable, so passing it
# as an argument would publish session_id and the repo root to every local user, and
# make the counter path below predictable enough to pre-plant a symlink at.
# The measured-handoff nudge tells the executor to run this script; resolved beside
# the hook so a hook installed without it can fail open instead of sending the
# executor after a file that is not there.
# Located from the script's RESOLVED path, so a hook reached through a symlink still
# finds its siblings instead of silently failing open; BASH_SOURCE is the fallback
# where neither realpath nor readlink -f exists.
SELF="${BASH_SOURCE[0]}"
SELF="$(realpath -- "$SELF" 2>/dev/null || readlink -f -- "$SELF" 2>/dev/null || printf '%s' "$SELF")"
HOOK_DIR="$(cd "$(dirname -- "$SELF")" 2>/dev/null && pwd)"
CONTEXT_USAGE="$HOOK_DIR/../skills/executing-plans/scripts/context-usage.py"
# The classifier is a sibling module; absent, the hook fails open.
CLASSIFIER="$HOOK_DIR/plan_continue_classify.py"

# -I (isolated): `python3 -` otherwise puts the cwd — the user's repo, possibly a
# hostile clone — first on sys.path, so a planted hashlib.py would run as the user.
# The payload goes on fd 3 through a pipe: one environment string is capped at 128 KiB,
# and argv is world-readable in /proc. Every exit before Python reads it is an allow, and
# the closing `exit 0` keeps a SIGPIPE'd printf from reaching the host.
printf '%s' "$PAYLOAD" | PLAN_CONTINUE_CONTEXT_USAGE="$CONTEXT_USAGE" \
    PLAN_CONTINUE_CLASSIFIER="$CLASSIFIER" python3 -I - 3<&0 <<'PY'
import json, os, sys, hashlib, tempfile


def allow(msg=None):
    """Let the turn end. Optionally surface one line to the user."""
    if msg:
        json.dump({"systemMessage": msg}, sys.stdout)
    sys.exit(0)


# --------------------------------------------------------------------------
# plan_continue_classify.py, beside this script, is shared with the planning mod:
# the repo-root boundary, the hardened file reads (read_own_file, read_state),
# PLAN_CONTINUE_MAX parsing, the counter key, the staleness rule, PROMISE/ASK/WAIT/RESUME, the
# `ACTION NEEDED` and `reason:` carve-outs, clean() and both reason builders. A
# missing or failing module allows: this hook never traps a session on its own
# breakage.
# --------------------------------------------------------------------------
try:
    import importlib.util
    sys.dont_write_bytecode = True   # nothing written into the plugin directory
    _spec = importlib.util.spec_from_file_location(
        "plan_continue_classify", os.environ.get("PLAN_CONTINUE_CLASSIFIER", ""))
    classifier = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(classifier)
except Exception:
    allow()

MAX_NO_PROGRESS = classifier.parse_max(os.environ.get("GROK_PLAN_CONTINUE_MAX", "3"))

try:
    with os.fdopen(3, encoding="utf-8", errors="replace") as _fh:
        payload = json.loads(_fh.read() or "{}")
except Exception:
    allow()
if not isinstance(payload, dict):
    allow()
# Only the end of a turn is read: the session-end Stop's decision is ignored by Grok.
if payload.get("reason") not in (None, "end_turn"):
    allow()
# One continuation per turn: the Stop after a block carries stop_hook_active.
if payload.get("stop_hook_active") is True or payload.get("stopHookActive") is True:
    allow()

# The repo-root boundary (the module's find_repo_root): depth-bounded, `.git` files
# count, a world-writable candidate root is refused; None means allow.
root = classifier.find_repo_root(payload.get("cwd") or os.getcwd())
if root is None:
    allow()

# Opened component by component under the root with O_NOFOLLOW, FIFO-safe,
# owner-checked, 256 KB.
state = classifier.read_state(root)
if state is None:
    allow()
if state.get("state_status") == "state_error":
    allow("plan-continue: state_error; diagnose the execution snapshot before mutating it.")

phase = str(state.get("phase", "")).strip().lower()

# Legacy allow-list: a phase added to the old contract later fails
# OPEN. `blocked` means a documented Stop condition already halted the run and
# said so. `closeout` matters just as much: close-out ends by offering merge
# options that must not be auto-answered, and its remaining steps are short and
# end by deleting this file, so continuing through it buys nothing. It is also
# the phase at a master plan's sub-plan boundary. `handoff` is the measured stop
# of session-handoff.md: context-usage.py said so, and the reason is on record.
# Validated v2 snapshots instead use the structured disposition in the classifier.
if "schema_version" not in state and phase not in ("preflight", "task", "gate"):
    allow()

# Staleness — absent, garbage, FUTURE or >12h `updated` — is the module's rule.
stale = classifier.stale_message(state)
if stale is not None:
    allow(stale)

# --------------------------------------------------------------------------
# The last message. Grok's Stop input carries it as `last_assistant_message`. It is read
# to make a yes/no decision, never interpolated into the reason, which is built solely
# from clamped state-file fields.
# --------------------------------------------------------------------------
last_text = payload.get("last_assistant_message")
if not isinstance(last_text, str) or not last_text.strip():
    allow()


# --------------------------------------------------------------------------
# No-progress guard. Keyed per session so it needs no file in the user's repo.
# --------------------------------------------------------------------------
key = classifier.counter_key(state)
# Hashed, never interpolated raw: session_id is host-supplied and this is a
# filename. Folding the root in stops two repos in one session sharing a counter.
sid = hashlib.sha1(("%s|%s" % (payload.get("session_id") or "", root)).encode()).hexdigest()[:16]
counter_path = os.path.join(tempfile.gettempdir(), "grok-plan-continue-%s.json" % sid)

count = 0
try:
    rfd = os.open(counter_path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(rfd, "r") as fh:
        prev = json.load(fh)
    if prev.get("key") == key:
        count = int(prev.get("count", 0))
except Exception:
    pass

# `count` is the continuations already forced at this key; the module releases the
# turn (with a system_message) once it reaches MAX_NO_PROGRESS.
try:
    result = classifier.classify({"state": state, "last_text": last_text, "count": count,
                                  "max": MAX_NO_PROGRESS,
                                  "context_usage_path": os.environ.get("PLAN_CONTINUE_CONTEXT_USAGE", "")})
    decision = result.get("decision")
    reason = result.get("reason")
    message = result.get("system_message")
except Exception:
    allow()

if isinstance(message, str):   # the shared module names Claude Code's switches
    message = message.replace("Raise PLAN_CONTINUE_MAX or unset PLAN_CONTINUE",
                              "Raise GROK_PLAN_CONTINUE_MAX or unset GROK_PLAN_CONTINUE")
    message = message.replace("in its own Bash call", "in its own run_terminal_command call")

if decision != "block" and not message:
    allow()     # the classifier let it end; the counter is not touched

# The classifier matched: count this continuation, whether or not the guard released it.
count += 1
try:
    # O_NOFOLLOW: the tmpdir is world-writable, and a symlink pre-planted here would
    # make open(path,"w") overwrite whatever it points at — an arbitrary file write as
    # the user. 0600 keeps the counter unreadable by whoever planted it.
    wfd = os.open(counter_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(wfd, "w") as fh:
        json.dump({"key": key, "count": count}, fh)
except Exception:
    # A count that cannot be stored leaves no loop guard, so this stop is allowed
    # rather than blocked: a block now could repeat on every turn end.
    allow(message if isinstance(message, str) and message else
          "plan-continue: the no-progress count could not be stored, so there is no "
          "loop guard; letting the turn end.")

if decision != "block" or not isinstance(reason, str) or not reason:
    allow(message if isinstance(message, str) else None)

json.dump({"decision": "block", "reason": reason}, sys.stdout)
sys.exit(0)
PY

# The invariant this file claims is "every exit is 0", and it must be the script's
# own rather than borrowed from the host's fail-open treatment of odd exit codes:
# python3 absent from PATH (127), an OOM kill, or a bad env override would otherwise
# leak that code to a host that may one day read it as fail-closed.
exit 0
