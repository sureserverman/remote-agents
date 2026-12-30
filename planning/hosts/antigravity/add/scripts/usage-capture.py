#!/usr/bin/env python3
"""Record one Antigravity statusLine context sample into the private run sidecar.

    usage-capture.py --write < statusline.json

Reads Antigravity's statusLine JSON from stdin and writes a bounded, atomic, private
sample to <project>/.claude/plan-context.json only when every fact is trustworthy:

- the payload names a top-level conversation (`conversationId`/`conversation_id`, with
  `rootConversationId` absent or equal — a subagent sample is refused);
- `cwd` and `workspace` resolve to the current checkout, and the run state at that
  checkout's `.claude/plan-progress.json` is owned by this worktree and this branch
  and has a successful transition receipt for its run id;
- exact integer tokens come from `current_usage` (input plus cache-read and
  cache-creation tokens, as core's transcript reader counts them) and the window from
  `context_window`; a rounded `used_percentage` alone is never converted into tokens;
- model is present and not disabled (`disabled: true` / `enabled: false` is refused).
- optional exact `compaction_limit`/`limit` is recorded as the measured limit. The
  host's `context_window_size` is raw capacity; pass the measured compaction ceiling as
  `limit` (or `--limit` to context-usage) when it is known to be lower.

It prints `{"written": true|false, "reason": ...}` on stdout and always exits 0, so a
status-line command never disturbs the session. Writes use O_EXCL 0600 temp + rename,
reject symlinks/non-regular files and cap the store at 64 KiB.
"""
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

STORE = "plan-context.json"
SCHEMA = "antigravity-plan-context.v1"
MAX_STORE_BYTES = 64 * 1024
MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_SESSIONS = 8
MAX_GREENS = 64
MAX_SCAN = 200
GREEN_SUBJECT = re.compile(r"^(?:Sub-plan\s+(\d+)\s+)?Stage\s+(\d+)\s+green\b", re.I)


def _iso(ts):
    return ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(ts):
    if not isinstance(ts, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _open_dir_chain(root):
    fds = [os.open(root, os.O_RDONLY | os.O_DIRECTORY)]
    try:
        fds.append(os.open(".claude", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                           dir_fd=fds[0]))
    except Exception:
        os.close(fds[0])
        raise
    return fds


def read_store(root):
    fds = []
    try:
        fds = _open_dir_chain(root)
        fds.append(os.open(STORE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[1]))
        st = os.fstat(fds[-1])
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_size > MAX_STORE_BYTES):
            return None
        fh = os.fdopen(fds[-1], "r", encoding="utf-8", errors="replace")
        fds.pop()
        with fh:
            data = json.loads(fh.read(MAX_STORE_BYTES + 1))
    except Exception:
        return None
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return None
    if data.get("schema") != SCHEMA:
        return None
    return data


def _sweep_tmp(dir_fd):
    try:
        names = os.listdir(dir_fd)
    except OSError:
        return
    now = datetime.datetime.now().timestamp()
    for n in names:
        if n.startswith(f".{STORE}.") and n.endswith(".tmp"):
            try:
                st = os.stat(n, dir_fd=dir_fd, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and now - st.st_mtime > 60:
                    os.unlink(n, dir_fd=dir_fd)
            except OSError:
                pass


def write_store(root, data):
    body = json.dumps(data, separators=(",", ":")) + "\n"
    if len(body.encode("utf-8")) > MAX_STORE_BYTES:
        return False
    fds, tmp = [], f".{STORE}.{os.getpid()}.tmp"
    try:
        fds = _open_dir_chain(root)
        if os.fstat(fds[1]).st_uid != os.getuid():
            return False
        _sweep_tmp(fds[1])
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=fds[1])
        try:
            os.write(fd, body.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, STORE, src_dir_fd=fds[1], dst_dir_fd=fds[1])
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


def head_of(root):
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "-q", "HEAD"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def current_branch(root):
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def greens_between(root, old, new):
    def git(*a):
        try:
            return subprocess.run(["git", "-C", str(root), *a], capture_output=True,
                                  text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
    subjects = None
    if old:
        anc = git("merge-base", "--is-ancestor", old, new)
        if anc is not None and anc.returncode == 0:
            r = git("log", "--reverse", f"--max-count={MAX_SCAN}", "--format=%s", f"{old}..{new}")
            if r is not None and r.returncode == 0:
                subjects = r.stdout.splitlines()
    if subjects is None:
        r = git("log", "-1", "--format=%s", new)
        subjects = r.stdout.splitlines()[:1] if r is not None and r.returncode == 0 else []
    return [(int(m.group(1)) if m.group(1) else None, int(m.group(2)))
            for m in map(GREEN_SUBJECT.match, subjects) if m]


def add_greens(greens, found, tokens, base, compacted):
    out = list(greens)
    new = []
    for sp, n in found:
        last = out[-1] if out else None
        if isinstance(last, dict) and (last.get("sub_plan"), last.get("stage")) == (sp, n):
            continue
        g = {"sub_plan": sp, "stage": n, "cost": None, "from": base, "at": tokens,
             "after_compaction": False}
        out.append(g)
        new.append(g)
    if new:
        new[-1]["cost"], new[-1]["after_compaction"] = tokens - base, bool(compacted)
    return out, bool(new)


def _displayed_root(cwd):
    """The worktree of the run plan-progress.py marks current from cwd, else None."""
    try:
        prog = Path(__file__).resolve().parents[1] / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
        import importlib.util
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("antigravity_plan_progress", prog)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sf = mod.current_run(cwd)["state_file"]
        return str(Path(sf).parent.parent) if sf is not None else None
    except Exception:
        return None


def _read_state_file(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES:
            return None
        state = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _state_at(cwd):
    """(root, state) from the displayed run's worktree, else nearest ancestor state."""
    pinned = _displayed_root(cwd)
    if pinned is not None:
        state = _read_state_file(Path(pinned) / ".claude" / "plan-progress.json")
        if state is not None:
            return pinned, state
    try:
        p = Path(cwd).resolve()
    except (OSError, ValueError):
        return None, None
    for d in (p, *p.parents):
        f = d / ".claude" / "plan-progress.json"
        if f.is_file():
            state = _read_state_file(f)
            if state is None:
                return None, None
            return str(d), state
    return None, None


def _state_ok_for(state, root, workspace_root=None):
    """The state must belong to this exact worktree/branch and carry a successful
    transition receipt for its run id."""
    if not isinstance(state, dict):
        return None
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    run_id = state.get("run_id")
    revision = state.get("revision")
    if not isinstance(run_id, str) or not run_id:
        return None
    if type(revision) is not int or revision < 0:
        return None
    owner_root = owner.get("root")
    if not isinstance(owner_root, str):
        return None
    try:
        if os.path.realpath(owner_root) != os.path.realpath(root):
            return None
    except OSError:
        return None
    branch = owner.get("branch")
    if not isinstance(branch, str) or not branch:
        return None
    actual = current_branch(root)
    if actual is not None and actual != branch:
        return None
    receipts = state.get("receipts")
    if not isinstance(receipts, dict) or not receipts:
        return None
    ok = False
    for rec in receipts.values():
        if not isinstance(rec, dict):
            continue
        receipt = rec.get("receipt")
        if isinstance(receipt, dict) and receipt.get("status") == "ok" \
                and receipt.get("run_id") == run_id:
            ok = True
            break
    if not ok:
        return None
    return {"run_id": run_id, "revision": revision, "branch": branch, "root": root}


def _first_str(*vals):
    for v in vals:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _exact_int(*vals):
    for v in vals:
        if type(v) is int:
            return v
    return None


def _exact_usage_tokens(usage):
    """input + cache_creation + cache_read tokens from one usage object, or None.

    All present fields must be non-negative exact ints; output tokens and cumulative
    totals are not part of the context reading. `input_tokens` must be present.
    """
    if not isinstance(usage, dict) or type(usage.get("input_tokens")) is not int:
        return None
    total = 0
    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        val = usage.get(key)
        if key in usage and val is not None:
            if type(val) is not int or val < 0:
                return None
            total += val
    return total


def extract_payload(payload, cwd_default):
    """Return (facts, reason). facts is None on any refusal."""
    if not isinstance(payload, dict):
        return None, "payload is not a JSON object"
    if payload.get("disabled") is True or payload.get("enabled") is False:
        return None, "telemetry disabled"
    conv = _first_str(payload.get("conversationId"), payload.get("conversation_id"),
                      payload.get("session_id"),
                      (payload.get("session") or {}).get("conversation_id")
                      if isinstance(payload.get("session"), dict) else None)
    root_conv = _first_str(payload.get("rootConversationId"),
                           payload.get("root_conversation_id"),
                           payload.get("rootConversationID"),
                           (payload.get("session") or {}).get("root_conversation_id")
                           if isinstance(payload.get("session"), dict) else None)
    if not conv:
        return None, "no conversationId"
    if root_conv is not None and root_conv != conv:
        return None, "sample is from a subagent (rootConversationId differs)"
    ws = payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
    cwd = _first_str(payload.get("cwd"), ws.get("current_dir"), ws.get("cwd"),
                     ws.get("repo_root"), cwd_default)
    if not cwd or not os.path.isdir(cwd):
        return None, "cwd is not an existing directory"
    workspace_root = _first_str(ws.get("repo_root"), ws.get("root"), ws.get("workspace_root"),
                                ws.get("project_dir"), ws.get("current_dir"),
                                payload.get("workspaceRoot"), payload.get("workspace_root"))
    if workspace_root is None and isinstance(payload.get("workspace"), str):
        workspace_root = payload.get("workspace")
    model = payload.get("model")
    if isinstance(model, dict):
        model = _first_str(model.get("id"), model.get("modelId"), model.get("name"))
    model = _first_str(payload.get("modelName"), payload.get("model_id"), model)
    if not model:
        return None, "no model"
    cw = payload.get("context_window") if isinstance(payload.get("context_window"), dict) else {}
    cu = payload.get("current_usage") if isinstance(payload.get("current_usage"), dict) else None
    if cu is None and isinstance(cw.get("current_usage"), dict):
        cu = cw["current_usage"]
    tokens = _exact_usage_tokens(cu) if isinstance(cu, dict) else None
    if tokens is None:
        cu = cu if isinstance(cu, dict) else {}
        tokens = _exact_int(cu.get("context_tokens"), cu.get("total_tokens"),
                            cu.get("used_tokens"), cw.get("context_tokens"),
                            cw.get("tokens_used"), payload.get("context_tokens"),
                            payload.get("tokens_used"))
    if tokens is None and type(payload.get("current_usage")) is int:
        tokens = payload["current_usage"]
    if tokens is None or tokens < 0:
        return None, "no exact token count (rounded used_percentage is not converted)"
    window = _exact_int(cw.get("context_window_size"), cw.get("window"), cw.get("size"),
                        cu.get("context_window_size"), payload.get("context_window_size"),
                        payload.get("window"))
    if window is None or window <= 0:
        return None, "no positive context window"
    limit = _exact_int(payload.get("compaction_limit"), payload.get("limit"),
                       cw.get("compaction_limit"), cw.get("limit"),
                       cu.get("compaction_limit"), cu.get("limit"))
    if limit is not None and (limit <= 0 or limit > window):
        limit = None
    return {"conversation_id": conv, "root_conversation_id": conv, "cwd": cwd,
            "workspace_root": workspace_root, "model": model, "tokens": tokens,
            "window": window, "limit": limit}, None


def record(payload, cwd_default=None, now=None):
    """Fold one statusLine payload into the store. Returns (written, reason)."""
    facts, why = extract_payload(payload, cwd_default or os.getcwd())
    if facts is None:
        return False, why
    root, state = _state_at(facts["cwd"])
    if root is None or state is None:
        return False, "no plan state at this project"
    ok = _state_ok_for(state, root)
    if ok is None:
        return False, "run state is not owned by this worktree/branch or has no successful transition"
    ws_root = facts.get("workspace_root")
    try:
        if ws_root and os.path.realpath(ws_root) != os.path.realpath(root):
            return False, "workspace does not name this worktree's project root"
        if not (os.path.realpath(facts["cwd"]) == os.path.realpath(root)
                or os.path.realpath(facts["cwd"]).startswith(os.path.realpath(root) + os.sep)):
            return False, "cwd is outside the project root"
    except OSError:
        return False, "unresolvable path"
    stamp = _iso(now or datetime.datetime.now(datetime.timezone.utc))
    store = read_store(root) or {"schema": SCHEMA,
                                 "project_root": os.path.realpath(root), "sessions": {}}
    if store.get("project_root") != os.path.realpath(root):
        return False, "store project root disagrees"
    sessions = store["sessions"]
    sid = facts["conversation_id"]
    sha = head_of(root)
    e = sessions.get(sid)
    tokens, base_reset = facts["tokens"], False
    if not isinstance(e, dict) or type(e.get("tokens")) is not int \
            or e.get("run_id") != ok["run_id"] or e.get("conversation_id") != sid \
            or e.get("root_conversation_id") != sid:
        e = {"base": tokens, "changed": stamp, "greens": [], "head": sha, "compacted": False}
    else:
        if tokens < e["tokens"]:
            e["base"], e["compacted"] = tokens, True
            base_reset = True
        if tokens != e["tokens"]:
            e["changed"] = stamp
        if sha and sha != e.get("head"):
            old, e["head"] = e.get("head"), sha
            greens = e.get("greens") if isinstance(e.get("greens"), list) else []
            base = e.get("base") if type(e.get("base")) is int else tokens
            greens, new = add_greens(greens, greens_between(root, old, sha), tokens, base,
                                     e.get("compacted"))
            if new:
                e.pop("compacted", None)
                e["greens"], e["base"] = greens[-MAX_GREENS:], tokens
    e.update({
        "conversation_id": sid, "root_conversation_id": sid,
        "run_id": ok["run_id"], "revision": ok["revision"], "project_root": os.path.realpath(root),
        "branch": ok["branch"], "model": facts["model"],
        "tokens": tokens, "window": facts["window"], "limit": facts["limit"],
        "updated": stamp, "enabled": True,
    })
    e.pop("disabled", None)
    sessions[sid] = e
    keep = sorted(sessions, key=lambda k: str((sessions[k] or {}).get("updated")),
                  reverse=True)[:MAX_SESSIONS]
    store["sessions"] = {k: sessions[k] for k in keep}
    if not write_store(root, store):
        return False, "store write refused"
    return True, "written"


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true", required=True)
    args = ap.parse_args(argv)
    try:
        raw = sys.stdin.read(MAX_STORE_BYTES + 1)
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        payload = None
    written, why = record(payload)
    print(json.dumps({"written": written, "reason": why}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
