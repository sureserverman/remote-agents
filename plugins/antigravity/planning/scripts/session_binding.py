#!/usr/bin/env python3
"""Safe reader for the Antigravity run-bound status-line session sample.

Shared by the continuation Stop adapter and the recovery PreInvocation adapter. Returns
the bound session entry only when the sample is a fresh top-level conversation in the
exact current run/worktree/branch; unsafe paths (symlink/FIFO/wrong owner/oversize) are
refused, never followed.
"""
import datetime
import json
import os
import stat

SCHEMA = "antigravity-plan-context.v1"
MAX_STORE_BYTES = 64 * 1024
MAX_BINDING_AGE_S = 12 * 3600
BINDINGS = ".claude/plan-session-bindings.json"
BINDING_SCHEMA = "antigravity-session-bindings.v1"
FUTURE_S = 60
STORE = "plan-context.json"


def _safe_read(root, rel, limit=MAX_STORE_BYTES):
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


def _safe_write(root, rel, data, limit=MAX_STORE_BYTES):
    body = json.dumps(data, separators=(",", ":")) + "\n"
    if len(body.encode("utf-8")) > limit:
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


def read_json(root, rel, limit=MAX_STORE_BYTES):
    raw = _safe_read(root, rel, limit)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def write_json(root, rel, data, limit=MAX_STORE_BYTES):
    return _safe_write(root, rel, data, limit)



def bindings_root(root, state):
    """{conversation_id: entry} when the bindings file is valid, else None."""
    doc = read_json(root, BINDINGS)
    if not isinstance(doc, dict) or doc.get("schema") != BINDING_SCHEMA \
            or not isinstance(doc.get("bindings"), dict):
        return None
    return doc["bindings"]


def binding_ok(root, state, conversation):
    """Positive session-to-run binding from a transition observed in that session.

    There must be exactly one conversation bound to this run/project/branch, and that
    conversation must be `conversation`. Two bound conversations are ambiguous -> False.
    """
    bindings = bindings_root(root, state)
    if bindings is None:
        return False
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    state_branch = owner.get("branch") or state.get("branch")
    state_root = owner.get("root") or state.get("root") or root
    try:
        root_real = os.path.realpath(root)
        owner_root = os.path.realpath(state_root)
    except OSError:
        return False
    valid = []
    for cid, e in bindings.items():
        if not isinstance(e, dict) or e.get("conversation_id") != cid \
                or e.get("root_conversation_id") != cid:
            continue
        if e.get("run_id") != state.get("run_id") or e.get("branch") != state_branch:
            continue
        try:
            if os.path.realpath(e.get("project_root") or "") != root_real or root_real != owner_root:
                continue
        except OSError:
            continue
        try:
            ts = datetime.datetime.fromisoformat(str(e.get("updated", "")).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                continue
            age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
        except Exception:
            continue
        if age < -FUTURE_S or age > MAX_BINDING_AGE_S:
            continue
        valid.append(cid)
    return valid == [conversation]

def bound_entry(root, state, payload):
    """The top-level session entry bound to this exact run/worktree, or None."""
    conv = payload.get("conversationId") or payload.get("conversation_id")
    if not isinstance(conv, str) or not conv:
        return None
    root_conv = (payload.get("rootConversationId") or payload.get("root_conversation_id")
                 or payload.get("rootConversationID"))
    if root_conv is not None and root_conv != conv:
        return None
    if not binding_ok(root, state, conv):
        return None
    store = read_json(root, f".claude/{STORE}")
    if not isinstance(store, dict) or store.get("schema") != SCHEMA:
        return None
    if store.get("disabled") is True:
        return None
    try:
        if os.path.realpath(store.get("project_root") or "") != os.path.realpath(root):
            return None
    except OSError:
        return None
    e = (store.get("sessions") or {}).get(conv)
    if not isinstance(e, dict) or e.get("enabled") is False or e.get("disabled") is True:
        return None
    if e.get("conversation_id") != conv or e.get("root_conversation_id") != conv:
        return None
    if e.get("run_id") != state.get("run_id"):
        return None
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    b_branch = owner.get("branch") or state.get("branch")
    b_root = owner.get("root") or state.get("root") or root
    if e.get("branch") != b_branch:
        return None
    try:
        if os.path.realpath(b_root) != os.path.realpath(root):
            return None
        if os.path.realpath(e.get("project_root") or "") != os.path.realpath(root):
            return None
    except OSError:
        return None
    rev, erev = state.get("revision"), e.get("revision")
    if type(rev) is not int or type(erev) is not int or erev < 0 or erev > rev:
        return None
    if not isinstance(e.get("model"), str) or not e["model"].strip():
        return None
    try:
        ts = datetime.datetime.fromisoformat(str(e.get("updated", "")).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            return None
        age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    except Exception:
        return None
    if age < -FUTURE_S or age > MAX_BINDING_AGE_S:
        return None
    return e
