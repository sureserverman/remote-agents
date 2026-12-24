"""Claude's own permission hook, run as Claude runs it, for the tests that answer it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

#: In Claude's own order: what names the ask comes before what may be cut off.
BASH = {
    "session_id": "agent-1",
    "cwd": "/tmp",
    "prompt_id": "p-1",
    "hook_event_name": "PermissionRequest",
    "tool_name": "Bash",
    "tool_input": {"command": "cp a b", "description": "Copy a file"},
}


class ClaudePane:
    """The pane's one fact this agent needs: whether a question is on it. Never takes a key."""

    def __init__(self) -> None:
        self.asks: bool | None = True

    async def shows_dialog(self, _session_id) -> bool | None:
        return self.asks

    async def screen(self, _session_id) -> str | None:
        return None

    async def press_when(self, *_args) -> bool:
        raise AssertionError("Claude is answered through its hook, never by a key")

    async def settle_turn(self, _session_id) -> None:
        return None


def run_hook(activity: Path, session: object, payload: object = BASH) -> subprocess.Popen[bytes]:
    """Start the installed command on one payload and leave it waiting."""
    process = subprocess.Popen(
        [sys.executable, "-m", "remote_agents", "agent-event", "--activity-dir", str(activity)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, SESSION_ID_VARIABLE: str(session)},
    )
    assert process.stdin is not None
    process.stdin.write(json.dumps(payload).encode())
    process.stdin.close()
    process.stdin = None
    return process


def until(true, *, within: float = 10.0) -> None:
    end = time.monotonic() + within
    while not true():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def ended(process: subprocess.Popen[bytes]) -> bytes:
    """What the hook printed, once it left by itself, with success and no complaint."""
    out, err = process.communicate(timeout=10)
    assert (process.returncode, err) == (0, b"")
    return out
