#!/usr/bin/env python3
"""Antigravity PostToolUse hook: bind a top-level conversation to the exact run only
when that session's own successful state transition is observed.

The hook matches `run_command`. When the command invoked `plan-state.py transition`,
the hook had no tool error, and the current run state at the payload's cwd carries a
successful receipt for its run id, the hook records
`conversationId -> {run_id, revision, project_root, branch}` in
<project>/.claude/plan-session-bindings.json (0600 atomic, no links).

Status-line samples and continuation/recovery adapters accept a conversation only when
this positive binding exists for the exact run/worktree/branch; repository proximity
alone never suffices, and two conversations bound to one run are ambiguous (all refused).
Malformed input, subagents, failed commands, missing state or a write failure simply allow
and write nothing; the hook prints nothing and always exits 0.
"""
import json
import os
import re
import subprocess
import sys
import datetime
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
CLASSIFIER = PLUGIN_ROOT / "hooks" / "plan_continue_classify.py"
sys.path.insert(0, str(HERE))
import session_binding as sb  # noqa: E402

MUTATING = re.compile(r"plan-state\.py\s+transition\b")


def gather(cwd):
    try:
        p = Path(cwd).resolve()
    except (OSError, ValueError):
        return None
    for d in (p, *p.parents):
        if os.path.lexists(d / ".claude" / "plan-progress.json"):
            state = sb.read_json(str(d), ".claude/plan-progress.json")
            if not isinstance(state, dict):
                return None
            return {"root": str(d), "state": state}
    return None


def main():
    try:
        raw = sys.stdin.read(256 * 1024)
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    conv = payload.get("conversationId") or payload.get("conversation_id")
    root_conv = payload.get("rootConversationId") or payload.get("root_conversation_id") \
        or payload.get("rootConversationID")
    if not isinstance(conv, str) or not conv:
        return 0
    if root_conv is not None and root_conv != conv:
        return 0  # subagent
    if payload.get("error"):
        return 0
    tc = payload.get("toolCall")
    if not isinstance(tc, dict) or tc.get("name") != "run_command":
        return 0
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    cmd = args.get("CommandLine") or args.get("command") or ""
    if not isinstance(cmd, str) or not MUTATING.search(cmd):
        return 0
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        ws = payload.get("workspacePaths")
        cwd = ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else None
    if not cwd or not os.path.isdir(cwd):
        return 0
    gathered = gather(cwd)
    if gathered is None:
        return 0
    root, state = gathered["root"], gathered["state"]
    if state.get("state_status") == "state_error":
        return 0
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    run_id = state.get("run_id")
    revision = state.get("revision")
    branch = owner.get("branch")
    owner_root = owner.get("root")
    if not (isinstance(run_id, str) and run_id and type(revision) is int
            and isinstance(branch, str) and isinstance(owner_root, str)):
        return 0
    try:
        if os.path.realpath(owner_root) != os.path.realpath(root):
            return 0
    except OSError:
        return 0
    receipts = state.get("receipts")
    if not isinstance(receipts, dict) or not any(
            isinstance(r, dict) and isinstance(r.get("receipt"), dict)
            and r["receipt"].get("status") == "ok"
            and r["receipt"].get("run_id") == run_id for r in receipts.values()):
        return 0
    doc = sb.read_json(root, ".claude/plan-session-bindings.json") or {
        "schema": "antigravity-session-bindings.v1", "bindings": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("bindings"), dict):
        return 0
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    doc["schema"] = "antigravity-session-bindings.v1"
    doc["bindings"][conv] = {
        "conversation_id": conv, "root_conversation_id": conv,
        "run_id": run_id, "revision": revision,
        "project_root": os.path.realpath(root), "branch": branch,
        "updated": now,
    }
    # Keep bounded: newest 32 bindings.
    bindings = doc["bindings"]
    keep = sorted(bindings, key=lambda k: str((bindings[k] or {}).get("updated")),
                  reverse=True)[:32]
    doc["bindings"] = {k: bindings[k] for k in keep}
    sb.write_json(root, ".claude/plan-session-bindings.json", doc)
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
