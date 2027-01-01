"""Claude's hook for its tools: it writes down what the session does now.

Claude runs it before and after every tool call of every session on this computer, and waits for it
each time (docs/acceptance-claude-live-steps.md). So it costs as little as it can. A session that
is not ours ends at the first check, before anything is loaded, but not before the payload is read
to its end: a hook that leaves early breaks the pipe Claude still writes to. One that is ours loads
`json` and nothing of this package: the names it shares with the rest are spelled again here, and
`tests/provider_contract/per_provider/test_claude_quirks.py` holds them to the originals.

It is started as a module of its own, `python -I -m remote_agents.step_event <what happened>`, and
not as a word of `remote_agents`. Claude takes an exit of 2 before a tool as "refuse the tool", and
that is what an older release's parser answers to a word it does not know. Without this module
Python exits 1, which stops nothing. For the same reason it always exits 0 and prints nothing.

It reads the tool's name and the one key that names its command or its file, and nothing else of
what the tool was given or answered. What it writes is the file `adapters/agents/current_steps.py`
describes, which is gone when the tool ends, and with the turn at the latest.
"""

from __future__ import annotations

import os
import sys

SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID"
STEPS = "steps"
TURNS = "turns"
CHARACTERS = 160

#: The command's first word: what happened. Which of Claude's events is which is said once, in
#: `adapters/agents/claude/hooks.py`, and installed with each.
TOOL_BEGINS, TOOL_ENDS = "tool-begins", "tool-ends"
HELPER_BEGINS, HELPER_ENDS = "helper-begins", "helper-ends"
INTERRUPTED = "interrupted"

_ID = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
#: Past this a payload is not read whole, and says nothing. An edit's holds the file twice.
_PAYLOAD_BYTES = 64 * 1024 * 1024
_FILE_BYTES = 8192
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def default_activity_directory(home: str) -> str:
    return f"{home}/.local/state/remote-agents/activity"


def main(argv: list[str]) -> int:
    try:
        payload = sys.stdin.buffer.read(_PAYLOAD_BYTES)
        while sys.stdin.buffer.read(1024 * 1024):
            pass
        session = os.environ.get(SESSION_VARIABLE, "")
        if not session or len(session) > 128 or session[0] == "-" or not _ID.issuperset(session):
            return 0
        if argv[1:2] == ["--activity-dir"]:
            activity = argv[2]
        else:
            activity = default_activity_directory(os.path.expanduser("~"))
        _tell(argv[0], activity, session, payload)
    except Exception:
        # A step that is not shown, and never a word or an exit that Claude would act on.
        pass
    return 0


def _tell(what: str, activity: str, session: str, payload: bytes) -> None:
    import json

    said = json.loads(payload)
    # Grok runs Claude's hooks too, and its events name themselves twice.
    if "hookEventName" in said or not _runs_the_turn(activity, session, said["session_id"]):
        return
    helper, call = said.get("agent_id"), said.get("tool_use_id")
    folder = f"{activity}/{STEPS}"
    file = f"{folder}/{session}"
    if what == INTERRUPTED:
        if _is_a_folder(folder):
            os.unlink(file)
    elif what == HELPER_BEGINS:
        _put(folder, file, json.dumps(_step("helper", "", helper)))
    elif what == HELPER_ENDS:
        _clear(folder, file, helper, json.loads)
    elif helper is not None:
        return  # a helper's own tools: that it works is all that is said of it
    elif what == TOOL_BEGINS:
        step = _tool(said["tool_name"], said.get("tool_input"), call)
        if step is not None:
            _put(folder, file, json.dumps(step))
    elif what == TOOL_ENDS:
        _clear(folder, file, call, json.loads)


def _runs_the_turn(activity: str, session: str, conversation: object) -> bool:
    """Whether this Claude is the one whose turn runs in the session, by the turn's marker.

    Another one that a command of the turn started has the session's variable too, and a helper
    left in the background works on after the turn has ended.
    """
    marker = os.open(f"{activity}/{TURNS}/{session}", _READ)
    try:
        return os.read(marker, 256).decode("ascii").partition("\n")[0] == conversation
    finally:
        os.close(marker)


def _tool(name: object, given: object, call: object) -> dict[str, object] | None:
    told = given if isinstance(given, dict) else {}
    if name == "Bash":
        return _step("command", told.get("command"), call)
    if name in ("Edit", "Write"):
        path = told.get("file_path")
        return _step("file", path.rsplit("/", 1)[-1] if isinstance(path, str) else "", call)
    # The call that starts a helper is over at once, while the helper works on.
    return None if name == "Agent" else _step("tool", name, call)


def _step(kind: str, text: object, call: object) -> dict[str, object]:
    import time

    line = " ".join(text[:4096].split()) if isinstance(text, str) else ""
    if len(line) > CHARACTERS:
        line = line[: CHARACTERS - 1] + "…"
    began, named = time.time_ns() // 1_000_000, call[:256] if isinstance(call, str) else ""
    return {"step": {"kind": kind, "text": line, "began_ms": began, "call": named}}


def _is_a_folder(folder: str) -> bool:
    """Never through a link in its place."""
    return os.path.isdir(folder) and not os.path.islink(folder)


def _put(folder: str, file: str, text: str) -> None:
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        if not _is_a_folder(folder):
            return
    made = f"{folder}/.pending-{os.getpid()}"
    descriptor = os.open(made, _CREATE, 0o600)
    try:
        try:
            os.write(descriptor, text.encode())
        finally:
            os.close(descriptor)
        os.replace(made, file)
    except OSError:
        os.unlink(made)


def _clear(folder: str, file: str, call: object, loads) -> None:
    """Take the step of this call away, unless a newer one took its place."""
    if not isinstance(call, str) or not _is_a_folder(folder):
        return
    descriptor = os.open(file, _READ)
    try:
        now = loads(os.read(descriptor, _FILE_BYTES))
    finally:
        os.close(descriptor)
    if now["step"]["call"] == call[:256]:
        os.unlink(file)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
