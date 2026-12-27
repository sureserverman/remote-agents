#!/usr/bin/env python3
"""Antigravity PostToolUse hook: bind a top-level conversation to the exact run only
when that session's own successful state transition, or its resume of a held run, is
observed.

The hook matches `run_command`. It parses the actual command segment (not a string
mention such as grep), requiring a Python invocation of `plan-state.py transition`
or `plan-state.py set-blocker` with `--expected-revision`, `--operation-id` and optional
`--repo`. The hook then verifies in that target repository's state that revision advanced
from the expected revision to the current one and that the named operation-id has a
successful receipt of that operation at that revision; a set-blocker counts only when it
put the run back to work. Only then does it record
`conversationId -> {run_id, revision, project_root, branch}` in
<project>/.claude/plan-session-bindings.json (0600 atomic, no links).

A new observed transition or resume supersedes other conversations bound to the same run/worktree/
branch (a same-root handoff or successor session takes ownership). A binding file that
still holds two matching conversations is ambiguous and every reader refuses it.
Malformed input, subagents, failed commands, missing state or a write failure writes
nothing; the hook prints nothing and always exits 0.
"""
import datetime
import json
import os
import re
import shlex
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import session_binding as sb  # noqa: E402

STATE_LIMIT = 8 * 1024 * 1024  # plan_state.MAX_BYTES
BINDING_LIMIT = 64 * 1024
SEPARATORS = {"|", "||", "&&", ";", "&", "(", ")", "{", "}", "\n"}


OPERATIONS = ("transition", "set-blocker")
RUNNABLE = ("working", "repairing")
SHELL_VALUE = re.compile(r"\$\([^()]*\)|`[^`]*`|\$\{[^}]*\}|\$\w+")
FD_NUMBER = re.compile(r"(?<=\s)\d(?=[<>])")


def _op_id_matches(flag, actual):
    """The receipt id a flag names. The shell fills `$...` parts in before plan-state.py
    sees them, so only the fixed parts are compared; an id with no fixed part names nothing."""
    if flag == actual:
        return True
    fixed = SHELL_VALUE.split(flag)
    if len(fixed) < 2 or not any(re.search(r"\w", part) for part in fixed):
        return False
    return re.fullmatch(".+".join(re.escape(part) for part in fixed), actual) is not None


def _is_python(token):
    name = os.path.basename(token)
    return name in ("python", "python3") or name.startswith("python3.")


def _parse_flags(args):
    out = {"operation": None, "repo": None, "expected": None, "op_id": None}
    flags = (("repo", "--repo"), ("expected", "--expected-revision"),
             ("op_id", "--operation-id"))
    seen = set()
    i = 0
    while i < len(args):
        arg = args[i]
        matched = False
        for key, flag in flags:
            if arg == flag:
                if i + 1 >= len(args) or key in seen:
                    return None
                out[key] = args[i + 1]
                seen.add(key)
                i += 2
                matched = True
                break
            if arg.startswith(flag + "="):
                if key in seen:
                    return None
                out[key] = arg[len(flag) + 1:]
                seen.add(key)
                i += 1
                matched = True
                break
        if not matched:
            if arg not in OPERATIONS or out["operation"] is not None:
                return None  # another operation, or an argument plan-state.py would reject
            out["operation"] = arg
            i += 1
    if out["operation"] is None:
        return None
    if not isinstance(out["op_id"], str) or not out["op_id"] or "\x00" in out["op_id"]:
        return None
    if out["expected"] is None:
        return None
    if SHELL_VALUE.search(out["expected"]):
        out["expected"] = None  # unknown here; the receipt still has to match
        return out
    try:
        out["expected"] = int(out["expected"])
    except (TypeError, ValueError):
        return None
    if out["expected"] < 0:
        return None
    return out


HEREDOC = re.compile(r"(?<!<)<<(-?)[ \t]*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][A-Za-z0-9_]*))")
WRAPPERS = {"env", "exec", "command", "nohup", "time"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
PY_FLAGS_WITH_VALUE = {"-W", "-X"}
PY_SHORT_FLAGS = set("bBdEiIOPqsSuxR")
PY_LONG_FLAGS = ()


def _python_flag_step(token, segment, j):
    """Advance past one Python flag before a script operand, or return None if invalid.

    Only flags that do not execute a different operand (not -c/-m/-/--version/-h) and
    are not rejected are allowed; -W/-X consume their value.
    """
    if not token.startswith("-") or token == "-" or token.startswith("--"):
        return None
    if token in PY_FLAGS_WITH_VALUE:
        return j + 1 if j + 1 < len(segment) else None
    if token.startswith("-W") or token.startswith("-X"):
        return j if len(token) > 2 else None
    if token.startswith("-") and len(token) > 1 and set(token[1:]) <= PY_SHORT_FLAGS:
        return j
    return None


def _strip_heredocs(cmd):
    """Drop heredoc bodies (not operators) so text inside a document is not a command."""
    lines = cmd.splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        markers = list(HEREDOC.finditer(line))
        cleaned = line
        for match in reversed(markers):
            cleaned = cleaned[:match.start()] + cleaned[match.end():]
        out.append(cleaned)
        i += 1
        for match in markers:
            strip_tabs = bool(match.group(1))
            delim = match.group(2) or match.group(3) or match.group(4)
            while i < len(lines):
                candidate = lines[i].lstrip("\t") if strip_tabs else lines[i]
                i += 1
                if candidate == delim:
                    break
    return "\n".join(out)


def _command_index(segment):
    i = 0
    while i < len(segment):
        token = segment[i]
        if ASSIGNMENT.match(token):
            i += 1
            continue
        base = os.path.basename(token)
        if base in WRAPPERS:
            i += 1
            if base == "env":
                while i < len(segment) and (
                        segment[i].startswith("-") or ASSIGNMENT.match(segment[i])):
                    i += 1
            continue
        if base == "timeout":
            i += 1
            while i < len(segment) and segment[i].startswith("-"):
                i += 2 if segment[i] in ("-k", "-s", "--kill-after", "--signal") else 1
            i += 1  # the duration
            continue
        break
    return i


def parse_operations(cmd):
    """Flags of each real `python ... plan-state.py transition|set-blocker ...` in a shell
    command, last one first."""
    if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 64 * 1024:
        return []
    text = re.sub(r"\\\r?\n", "", _strip_heredocs(cmd)).replace("\n", " ; ")
    # shlex splits an unquoted $(...) at its brackets and reads the 2 of 2>&1 as an argument.
    text = SHELL_VALUE.sub(
        lambda m: m.group() if "plan-state.py" in m.group() else "${_}", text)
    text = FD_NUMBER.sub("", text)
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    if len(tokens) > 2000:
        return []
    segments, current = [], []
    redirect = False
    for token in tokens:
        if redirect:  # the file or descriptor a redirect names
            redirect = False
            continue
        if token and set(token) <= set("<>&|") and set(token) & set("<>"):
            redirect = True
            continue
        if token in SEPARATORS or (token and set(token) <= set("|&;(){}") and token):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    found = []
    for segment in segments:
        i = _command_index(segment)
        if i >= len(segment) or not _is_python(segment[i]):
            continue
        j = i + 1
        while j < len(segment) and segment[j].startswith("-"):
            nxt = _python_flag_step(segment[j], segment, j + 1)
            if nxt is None:
                j = -1
                break
            j = nxt
        if j < 0 or j >= len(segment) or os.path.basename(segment[j]) != "plan-state.py":
            continue
        parsed = _parse_flags(segment[j + 1:])
        if parsed is not None:
            found.insert(0, parsed)
    return found

def _read_state(root):
    state = sb.read_json(str(root), ".claude/plan-progress.json", STATE_LIMIT)
    return state if isinstance(state, dict) else None


def gather(cwd, repo_arg):
    """(root, state) for an explicit --repo path, else the nearest ancestor state."""
    try:
        base = Path(cwd).resolve()
    except (OSError, ValueError):
        return None
    # A path the shell fills in ("$PWD") is unknown here: use the nearest run state, which
    # still has to hold the matching receipt.
    if repo_arg is not None and not SHELL_VALUE.search(repo_arg):
        target = Path(repo_arg)
        if not target.is_absolute():
            target = base / target
        try:
            target = target.resolve()
        except (OSError, ValueError):
            return None
        if not target.is_dir():
            return None
        state = _read_state(target)
        return {"root": str(target), "state": state} if state is not None else None
    for d in (base, *base.parents):
        if os.path.lexists(d / ".claude" / "plan-progress.json"):
            state = _read_state(d)
            if state is None:
                return None
            return {"root": str(d), "state": state}
    return None


def _latest_receipt_ok(state, run_id, revision, parsed):
    """The state's newest receipt is the one this command would have written."""
    if parsed["expected"] is not None and parsed["expected"] + 1 != revision:
        return False
    receipts = state.get("receipts")
    if not isinstance(receipts, dict):
        return False
    for entry in receipts.values():
        receipt = entry.get("receipt") if isinstance(entry, dict) else None
        if (isinstance(receipt, dict)
                and receipt.get("operation") == parsed["operation"]
                and (parsed["operation"] == "transition"
                     or receipt.get("disposition") in RUNNABLE)
                and receipt.get("status") == "ok"
                and isinstance(receipt.get("operation_id"), str)
                and _op_id_matches(parsed["op_id"], receipt["operation_id"])
                and receipt.get("run_id") == run_id
                and receipt.get("revision") == revision):
            return True
    return False


def main():
    try:
        raw = sys.stdin.read(256 * 1024)
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    if payload.get("hookEventName") not in (None, "PostToolUse"):
        return 0
    conv = payload.get("conversationId") or payload.get("conversation_id")
    root_conv = (payload.get("rootConversationId") or payload.get("root_conversation_id")
                 or payload.get("rootConversationID"))
    if not isinstance(conv, str) or not conv:
        return 0
    if root_conv is not None and root_conv != conv:
        return 0  # subagent
    if payload.get("error"):
        return 0
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return 0
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cmd = args.get("CommandLine") or args.get("command") or ""
    operations = parse_operations(cmd)
    if not operations:
        return 0
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        workspace = payload.get("workspacePaths")
        cwd = (workspace[0] if isinstance(workspace, list) and workspace
               and isinstance(workspace[0], str) else None)
    if not cwd or not os.path.isdir(cwd):
        return 0
    for parsed in operations:
        if _bind(conv, cwd, parsed):
            break
    return 0


def _bind(conv, cwd, parsed):
    """Link the conversation if the state proves this command ran; True when it did."""
    gathered = gather(cwd, parsed["repo"])
    if gathered is None:
        return False
    root, state = gathered["root"], gathered["state"]
    if state.get("state_status") == "state_error":
        return False
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    run_id = state.get("run_id")
    revision = state.get("revision")
    branch = owner.get("branch")
    owner_root = owner.get("root")
    if not (isinstance(run_id, str) and run_id and type(revision) is int
            and isinstance(branch, str) and isinstance(owner_root, str)):
        return False
    try:
        root_real = os.path.realpath(root)
        if os.path.realpath(owner_root) != root_real:
            return False
    except OSError:
        return False
    if not _latest_receipt_ok(state, run_id, revision, parsed):
        return False
    doc = sb.read_json(root, sb.BINDINGS, BINDING_LIMIT)
    if doc is None:
        doc = {"schema": sb.BINDING_SCHEMA, "bindings": {}}
    if (not isinstance(doc, dict) or doc.get("schema") != sb.BINDING_SCHEMA
            or not isinstance(doc.get("bindings"), dict)):
        return False
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    bindings = {}
    for cid, entry in doc["bindings"].items():
        if cid == conv or not isinstance(entry, dict):
            continue
        try:
            same = (entry.get("run_id") == run_id and entry.get("branch") == branch
                    and os.path.realpath(entry.get("project_root") or "") == root_real)
        except OSError:
            same = False
        if not same:
            bindings[cid] = entry
    bindings[conv] = {
        "conversation_id": conv, "root_conversation_id": conv,
        "run_id": run_id, "revision": revision,
        "project_root": root_real, "branch": branch,
        "updated": now,
    }
    keep = [conv] + [k for k in sorted(
        (k for k in bindings if k != conv),
        key=lambda k: str((bindings[k] or {}).get("updated")), reverse=True)][:31]
    doc = {"schema": sb.BINDING_SCHEMA,
           "bindings": {k: bindings[k] for k in keep}}
    sb.write_json(root, sb.BINDINGS, doc, BINDING_LIMIT)
    return True


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
