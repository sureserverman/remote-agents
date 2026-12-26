#!/usr/bin/env python3
"""Antigravity PreInvocation hook that injects the run card once after a compaction.

Antigravity's PreInvocation fires before every model call. This adapter looks for a
reliable summary boundary - an explicit compaction/summary entry in the session
transcript, or an explicit summaryBoundary/contextCompacted field in the hook payload -
and never infers one from a token dip, startup or elapsed time. On the first request
after a NEW boundary in a top-level session positively bound to the exact run/worktree,
it prints exactly one PreInvocation result:

    {"injectSteps": [{"systemMessage": {"systemMessage": "<run-card>"}}],
     "terminationBehavior": ""}

The card comes from core's run-card.py and must name the bound run id/root; an ambiguous,
foreign, held or unbound session gets `{}` (no card). After injecting a boundary its
fingerprint is stored in <root>/.claude/plan-recovery.json (0600 atomic, no links), so the
next requests see no card and a replayed boundary is not injected twice. Without a
reliable boundary signal the explicit fallback is:

    python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>

which needs no supervisor and no hook. Malformed input, missing/unreadable transcript,
unsafe paths, timeout or a state/card write failure all fail open with `{}`.
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
SCRIPTS = PLUGIN_ROOT / "skills" / "executing-plans" / "scripts"
RUN_CARD = SCRIPTS / "run-card.py"
CLASSIFIER = PLUGIN_ROOT / "hooks" / "plan_continue_classify.py"
sys.path.insert(0, str(HERE))
import session_binding as sb  # noqa: E402

# agy 1.6.4 writes a compaction, manual or automatic, as a step of type CHECKPOINT.
COMPACTION_TYPES = {"checkpoint", "compaction", "context_compaction", "compaction_summary",
                    "summary", "context_summary", "context_compressed"}
RECOVERY_STATE = ".claude/plan-recovery.json"
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024
END_TAIL_BYTES = 256 * 1024


def timeout_arg():
    try:
        return max(0.05, float(os.environ.get("ANTIGRAVITY_RUN_CARD_TIMEOUT", "4")))
    except ValueError:
        return 4.0


def find_boundary(payload):
    """A stable fingerprint of the newest explicit compaction/summary boundary, or None.

    A boolean flag with no locator cannot tell a later request from a new boundary; a
    transcript line or a non-boolean locator is required. Unsupported boolean flags fail
    open to the documented manual run-card fallback instead of injecting on every call.
    """
    for key in ("summaryBoundary", "summary_boundary", "compactionBoundary",
                "compaction_boundary"):
        val = payload.get(key)
        if isinstance(val, bool):
            continue
        if isinstance(val, (str, int)) and str(val).strip():
            return hashlib.sha256(f"payload:{key}:{val}".encode()).hexdigest()
    loc = payload.get("compactionId") or payload.get("summaryId")
    if isinstance(loc, (str, int)) and not isinstance(loc, bool) and str(loc).strip():
        return hashlib.sha256(f"payload:{loc}".encode()).hexdigest()
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if not isinstance(tp, str) or not tp:
        return None
    try:
        fd = os.open(tp, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        st = os.fstat(fd)
        if (not os.path.isfile(tp) or st.st_uid != os.getuid()
                or (st.st_mode & 0o170000) != 0o100000
                or st.st_size > MAX_TRANSCRIPT_BYTES):
            os.close(fd)
            return None
        with os.fdopen(fd, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            base_off = max(0, size - END_TAIL_BYTES)
            fh.seek(base_off)
            raw = fh.read(END_TAIL_BYTES).decode("utf-8", "replace")
    except Exception:
        return None
    last = None
    pos = 0
    for line in raw.splitlines(keepends=True):
        stripped = line.strip()
        if stripped:
            try:
                obj = json.loads(stripped)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                kind = obj.get("type") or obj.get("event") or obj.get("kind")
                compact = obj.get("compaction")
                summary_boundary = obj.get("summaryBoundary") is True or obj.get("boundary") == "compaction"
                if (isinstance(kind, str) and kind.lower() in COMPACTION_TYPES) \
                        or (isinstance(compact, dict) and bool(compact)) or summary_boundary:
                    last = hashlib.sha256(
                        f"{base_off + pos}:{stripped}".encode("utf-8")).hexdigest()
        pos += len(line.encode("utf-8", "replace"))
    return last

def gather(cwd, timeout):
    try:
        r = subprocess.run([sys.executable, "-I", "-B", str(CLASSIFIER), "--inputs"],
                           input=json.dumps({"cwd": cwd, "max": "3"}),
                           capture_output=True, text=True, timeout=timeout,
                           cwd=str(PLUGIN_ROOT),
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else None
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def card_for(root, state, timeout):
    """The card for this exact bound run; "" when absent/ambiguous/stale."""
    try:
        r = subprocess.run([sys.executable, "-B", str(RUN_CARD), "--root", str(root)],
                           capture_output=True, text=True, timeout=timeout,
                           cwd=str(root),
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except Exception:
        return ""
    if r.returncode != 0 or not r.stdout.strip():
        return ""
    card = r.stdout.rstrip()
    if len(card.encode("utf-8")) > 2400:
        return ""
    run_id = str(state.get("run_id", ""))
    root_real = os.path.realpath(root)
    first_run = next((ln for ln in card.splitlines() if ln.startswith("Run: ")), "")
    # The card must name this bound run or, for a finished run's master card, its root.
    if run_id and run_id[:8] not in first_run:
        return ""
    if root_real not in card:
        return ""
    return card


def main():
    try:
        raw = sys.stdin.read(256 * 1024)
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        print("{}")
        return 0
    if not isinstance(payload, dict):
        print("{}")
        return 0
    if payload.get("hookEventName") not in (None, "PreInvocation"):
        print("{}")
        return 0
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        ws = payload.get("workspacePaths")
        cwd = ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else None
    if not cwd or not os.path.isdir(cwd):
        print("{}")
        return 0
    timeout = timeout_arg()
    boundary = find_boundary(payload)
    if not boundary:
        print("{}")
        return 0
    gathered = gather(cwd, timeout)
    if not isinstance(gathered, dict):
        print("{}")
        return 0
    root, state = gathered.get("root"), gathered.get("state")
    if not isinstance(root, str) or not isinstance(state, dict) \
            or state.get("state_status") == "state_error":
        print("{}")
        return 0
    disposition = state.get("disposition")
    if state.get("blocker") is not None and disposition in (
            "waiting_external", "awaiting_owner_decision", "handoff"):
        print("{}")
        return 0
    if disposition in ("waiting_external", "awaiting_owner_decision", "handoff"):
        print("{}")
        return 0
    entry = sb.bound_entry(root, state, payload)
    if entry is None:
        print("{}")
        return 0
    conv = entry.get("conversation_id")
    rec = sb.read_json(root, RECOVERY_STATE)
    if rec is None:
        rec = {"run_id": state.get("run_id"), "injections": {}}
    if not isinstance(rec, dict) or not isinstance(rec.get("injections"), dict) \
            or rec.get("run_id") != state.get("run_id"):
        rec = {"run_id": state.get("run_id"), "injections": {}}
    if rec["injections"].get(conv) == boundary:
        print("{}")
        return 0
    card = card_for(root, state, timeout)
    if not card:
        print("{}")
        return 0
    rec["injections"][conv] = boundary
    rec["injected_at"] = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")
    if not sb.write_json(root, RECOVERY_STATE, rec):
        print("{}")
        return 0
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": card}}],
                      "terminationBehavior": ""}))
    return 0


if __name__ == "__main__":
    try:
        _rc = main()
    except Exception:
        try:
            print("{}")
        except Exception:
            pass
        _rc = 0
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(_rc)
