#!/usr/bin/env python3
"""Antigravity Stop hook adapter for plan continuation.

Reads the native Stop payload on stdin, uses `../hooks/plan_continue_classify.py`
(through its `--inputs` contract and its classifier CLI) and answers:
  - `{"decision": "continue", "reason": "..."}` only for an eligible early normal stop
  - `{"decision": "allow"}` for every other case
Always exits 0; missing, malformed, stale, foreign, cancelled, errored, exhausted or
timed-out input allows the stop. Opt-in: ANTIGRAVITY_PLAN_CONTINUE=1 (or
AGY_PLAN_CONTINUE=1) and optional ANTIGRAVITY_PLAN_CONTINUE_MAX.

Installed Stop payload spellings this adapter keys on:
  - `terminationReason`: only `NO_TOOL_CALL` is a normal turn end; every cancellation,
    host limit, error and terminal/custom reason stands.
  - `continuationActive`: true when the loop was already continued on this turn.
  - `error` non-empty refuses.
  - `conversationId` / optional `rootConversationId`: must match a top-level bound
    session; a subagent or foreign conversation is refused.
  - `cwd`: the agent's working directory; the hook process cwd is the plugin folder and
    is never used as the project.
The durable counter lives at <project>/.claude/plan-continue-count.json (0600 atomic,
no symlink/FIFO), keyed by the classifier's phase/stage/task key and the run id.
"""
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
CLASSIFIER = PLUGIN_ROOT / "hooks" / "plan_continue_classify.py"
CONTEXT_USAGE = PLUGIN_ROOT / "skills" / "executing-plans" / "scripts" / "context-usage.py"
COUNTER = ".claude/plan-continue-count.json"
MAX_COUNTER_BYTES = 64 * 1024
BINDING_MAX_AGE_S = 12 * 3600
BINDING_FUTURE_S = 60
ALLOW = {"decision": "allow"}


def allow():
    print(json.dumps(ALLOW))
    return 0


def timeout_arg():
    try:
        return max(0.0001, float(os.environ.get("ANTIGRAVITY_PLAN_CONTINUE_HOOK_TIMEOUT", "4")))
    except ValueError:
        return 4.0


def safe_read(root, rel, limit=MAX_COUNTER_BYTES):
    """The file's bytes under root/.claude via O_NOFOLLOW, regular, owner-only; None on
    any refusal (symlink, FIFO, wrong owner, too big, unreadable)."""
    fds = []
    try:
        fds.append(os.open(str(root), os.O_RDONLY | os.O_DIRECTORY))
        fds.append(os.open(".claude", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                           dir_fd=fds[0]))
        name = rel.split("/", 1)[1] if "/" in rel else rel
        fds.append(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[1]))
        st = os.fstat(fds[-1])
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_size > limit):
            return None
        with os.fdopen(fds.pop(), "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit + 1)
    except Exception:
        return None
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def safe_write(root, rel, data):
    """Atomic 0600 O_EXCL temp + rename under root/.claude; refuses links and foreign
    directories; False on any refusal."""
    body = json.dumps(data, separators=(",", ":")) + "\n"
    if len(body.encode("utf-8")) > MAX_COUNTER_BYTES:
        return False
    fds, tmp = [], f".{os.path.basename(rel)}.{os.getpid()}.tmp"
    try:
        fds.append(os.open(str(root), os.O_RDONLY | os.O_DIRECTORY))
        fds.append(os.open(".claude", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                           dir_fd=fds[0]))
        if os.fstat(fds[1]).st_uid != os.getuid():
            return False
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=fds[1])
        try:
            os.write(fd, body.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, os.path.basename(rel), src_dir_fd=fds[1], dst_dir_fd=fds[1])
        tmp = None
        return True
    except Exception:
        return False
    finally:
        if tmp is not None and len(fds) == 2:
            try:
                os.unlink(tmp, dir_fd=fds[1])
            except OSError:
                pass
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def read_last_text(payload):
    for key in ("lastAssistantMessage", "last_assistant_message", "last_text"):
        v = payload.get(key)
        if isinstance(v, str) and v.strip():
            return v
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if not isinstance(tp, str) or not tp:
        return ""
    try:
        fd = os.open(tp, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > 8 * 1024 * 1024:
            os.close(fd)
            return ""
        with os.fdopen(fd, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 128 * 1024))
            raw = fh.read(128 * 1024).decode("utf-8", "replace")
    except Exception:
        return ""
    texts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            for cand in (obj, obj.get("message"), obj.get("response")):
                if not isinstance(cand, dict):
                    continue
                role = cand.get("role")
                if role is not None and role != "assistant":
                    continue
                content = cand.get("content", cand.get("text"))
                if isinstance(content, str):
                    texts.append(content)
                elif isinstance(content, list):
                    parts = [p.get("text") for p in content if isinstance(p, dict)
                             and isinstance(p.get("text"), str)]
                    if parts:
                        texts.append("\n".join(parts))
                elif isinstance(obj.get("assistantMessage"), str):
                    texts.append(obj["assistantMessage"])
    return texts[-1] if texts else ""


def binding_ok(root, state, payload):
    """Positive top-level session-to-run binding from the run-bound status-line sample."""
    conv = payload.get("conversationId") or payload.get("conversation_id")
    if not isinstance(conv, str) or not conv:
        return False
    root_conv = payload.get("rootConversationId") or payload.get("root_conversation_id")
    if root_conv is not None and root_conv != conv:
        return False
    raw = safe_read(root, ".claude/plan-context.json")
    if raw is None:
        return False
    try:
        store = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(store, dict) or store.get("schema") != "antigravity-plan-context.v1":
        return False
    if store.get("disabled") is True:
        return False
    try:
        if os.path.realpath(store.get("project_root") or "") != os.path.realpath(root):
            return False
    except OSError:
        return False
    e = (store.get("sessions") or {}).get(conv)
    if not isinstance(e, dict) or e.get("enabled") is False:
        return False
    if e.get("conversation_id") != conv or e.get("root_conversation_id") != conv:
        return False
    if e.get("run_id") != state.get("run_id"):
        return False
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    if e.get("branch") != owner.get("branch"):
        return False
    try:
        if os.path.realpath(owner.get("root") or "") != os.path.realpath(root):
            return False
        if os.path.realpath(e.get("project_root") or "") != os.path.realpath(root):
            return False
    except OSError:
        return False
    rev, erev = state.get("revision"), e.get("revision")
    if type(rev) is not int or type(erev) is not int or erev < 0 or erev > rev:
        return False
    if not isinstance(e.get("model"), str) or not e["model"].strip():
        return False
    try:
        import datetime
        ts = datetime.datetime.fromisoformat(str(e.get("updated", "")).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            return False
        age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    except Exception:
        return False
    if age < -BINDING_FUTURE_S or age > BINDING_MAX_AGE_S:
        return False
    return True


def sanitize_reason(text, limit=2048):
    if not isinstance(text, str) or not text.strip():
        return "Continue the authorized plan work in this run."
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs")
                   or c in "\n\t ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    data = text.encode("utf-8", "replace")
    if len(data) > limit:
        text = data[:limit - 16].decode("utf-8", "ignore") + "\n...(truncated)"
    return text


def run_classifier(args, payload, timeout):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run([sys.executable, "-I", "-B", str(CLASSIFIER), *args],
                           input=json.dumps(payload), capture_output=True, text=True,
                           timeout=timeout, cwd=str(PLUGIN_ROOT), env=env)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout) if r.stdout.strip() else None
    except ValueError:
        return None


def main():
    try:
        raw = sys.stdin.read(256 * 1024)
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        return allow()
    if not isinstance(payload, dict):
        return allow()
    if os.environ.get("ANTIGRAVITY_PLAN_CONTINUE") != "1" \
            and os.environ.get("AGY_PLAN_CONTINUE") != "1":
        return allow()
    # Normal turn ends only. Cancellations, host limits, errors and terminal hooks stand.
    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return allow()
    if payload.get("error"):
        return allow()
    for k in ("pendingApproval", "pending_approval", "awaitingApproval", "awaiting_approval",
              "isSubagent", "is_subagent"):
        if payload.get(k):
            return allow()
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        ws = payload.get("workspacePaths")
        cwd = ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else None
    if not cwd or not os.path.isdir(cwd):
        return allow()
    timeout = timeout_arg()
    raw_max = os.environ.get("ANTIGRAVITY_PLAN_CONTINUE_MAX") \
        or os.environ.get("AGY_PLAN_CONTINUE_MAX") or ""
    gathered = run_classifier(["--inputs"], {"cwd": cwd, "max": raw_max}, timeout)
    if not isinstance(gathered, dict):
        return allow()
    root, state, key, max_c = (gathered.get("root"), gathered.get("state"),
                               gathered.get("key"), gathered.get("max"))
    if not isinstance(root, str) or not isinstance(state, dict) or not isinstance(key, str):
        return allow()
    if state.get("state_status") == "state_error":
        return allow()
    # Deliberate stops: blockers, pending owner decisions, held/handoff and finished
    # runs that are not owed a master close-out allow; classifier decides complete.
    disposition = state.get("disposition")
    if state.get("blocker") is not None and disposition in (
            "waiting_external", "awaiting_owner_decision", "handoff"):
        return allow()
    if disposition in ("awaiting_owner_decision", "handoff", "waiting_external"):
        return allow()
    if type(max_c) is not int or max_c <= 0:
        max_c = 3
    if not binding_ok(root, state, payload):
        return allow()
    last_text = read_last_text(payload)
    if "ACTION NEEDED" in last_text:
        return allow()
    raw_counter = safe_read(root, COUNTER)
    if raw_counter is None:
        if os.path.exists(os.path.join(root, ".claude", "plan-continue-count.json")):
            # An unreadable/symlinked/FIFO/oversized counter is malformed: stop safely.
            return allow()
        counter = {"run_id": state.get("run_id"), "counts": {}}
    else:
        try:
            counter = json.loads(raw_counter)
        except ValueError:
            return allow()
        if not isinstance(counter, dict) or not isinstance(counter.get("counts"), dict):
            return allow()
        if counter.get("run_id") != state.get("run_id"):
            counter = {"run_id": state.get("run_id"), "counts": {}}
    entry = counter["counts"].get(key)
    if entry is None:
        entry = {"count": 0, "last_event": None}
    if not isinstance(entry, dict) or type(entry.get("count")) is not int or entry["count"] < 0:
        return allow()
    sig_fields = {k: payload.get(k) for k in (
        "conversationId", "rootConversationId", "executionNum", "terminationReason",
        "continuationActive", "error", "transcriptPath", "cwd")}
    sig_fields["state"] = [state.get("run_id"), state.get("revision"), key]
    sig = hashlib.sha256(json.dumps(sig_fields, sort_keys=True).encode()).hexdigest()
    if entry.get("last_event") == sig:
        return allow()  # replayed event: one continuation, never a doubled count
    count = entry["count"]
    result = run_classifier([], {
        "state": state, "last_text": last_text, "count": count, "max": max_c,
        "context_usage_path": str(CONTEXT_USAGE), "check_updated": True,
    }, timeout)
    if not isinstance(result, dict) or result.get("decision") != "block":
        return allow()
    next_entry = {"count": count + 1, "last_event": sig}
    counter["counts"][key] = next_entry
    if not safe_write(root, COUNTER, counter):
        return allow()  # counter write failed: never loop unbounded
    reason = sanitize_reason(result.get("reason"))
    print(json.dumps({"decision": "continue", "reason": reason}))
    return 0


if __name__ == "__main__":
    try:
        _rc = main()
    except Exception:
        # A Stop hook fails open, always, with a valid JSON object.
        try:
            print(json.dumps(ALLOW))
        except Exception:
            pass
        _rc = 0
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(_rc)
