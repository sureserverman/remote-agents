#!/usr/bin/env bash
# run-card.sh — for a host to run as a hook after a compaction: print the run card (where the plan run
# in flight is, and the calls it needs next). The card is run-card.py's, from this build.
#
# WHERE IT LOOKS: the repo of the payload's `cwd`, else of the working folder. The payload's
# `transcript_path` says which worktree's run the session drives; when it names none, only a
# run in the folder's own worktree is printed (run-card.py, WHOSE SESSION).
#
# WHAT IT PRINTS GOES INTO THE MODEL'S CONTEXT, so every failure prints nothing: no run, a
# payload that is not JSON, no python3. It always exits 0.
set -uo pipefail
command -v python3 >/dev/null 2>&1 || { cat >/dev/null; exit 0; }
# With neither realpath nor readlink -f (older macOS) the path as given: never the working folder.
SELF="${BASH_SOURCE[0]}"
SELF="$(realpath -- "$SELF" 2>/dev/null || readlink -f -- "$SELF" 2>/dev/null || printf '%s' "$SELF")"
HOOK_DIR="$(cd "$(dirname -- "$SELF")" 2>/dev/null && pwd)" || { cat >/dev/null; exit 0; }
# -I (isolated): the repo the hook runs in never reaches sys.path.
python3 -I -c '
import json, os, sys
p = json.loads(sys.stdin.read())
cwd, transcript = p.get("cwd", "."), p.get("transcript_path")
if not isinstance(cwd, str) or not os.path.isdir(cwd):
    sys.exit(1)
os.execv(sys.executable, [sys.executable, "-I", sys.argv[1], "--root", cwd,
                          "--session-transcript=" + (transcript if isinstance(transcript, str) else "")])
' "$HOOK_DIR/../skills/executing-plans/scripts/run-card.py" 2>/dev/null || true
exit 0
