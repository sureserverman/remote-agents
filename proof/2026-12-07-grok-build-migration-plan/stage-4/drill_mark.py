"""Stage 4 gate drill: is the conversation mark a plain Grok launch records Grok's own session id?

Usage: .venv/bin/python <this> <scratch dir>

Signed-in Grok 2.0.13, the owner's login bound read-only into a disposable HOME (DEC-145);
its stat is compared before and after. A private tmux server, ended with kill-session. No
prompt is sent. Prints allowlisted facts only: whether ids match, folders match, and which
screen words appeared. No answer text, transcript or credential.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.domain.models import SessionId

GROK = "/tmp/ra-grok-run.Hh0tXHLw/grok"
OWNER_AUTH = Path.home() / ".grok" / "auth.json"
SCRATCH = Path(sys.argv[1]).resolve()
SOCKET = f"remote-agents-test-drill-{uuid4().hex[:8]}"


def stat() -> tuple[int, int, int]:
    s = OWNER_AUTH.stat()
    return s.st_ino, s.st_size, s.st_mtime_ns


def tmux(*args: str) -> str:
    return subprocess.run(
        ("tmux", "-L", SOCKET, *args), capture_output=True, text=True, check=False
    ).stdout


def screen_has(target: str, needles: tuple[str, ...], timeout: float) -> str | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        screen = tmux("capture-pane", "-p", "-t", target)
        for needle in needles:
            if needle in screen:
                return needle
        time.sleep(0.3)
    return None


def main() -> int:
    before = stat()
    home = SCRATCH / "home"
    (home / ".grok" / "hooks").mkdir(parents=True)
    (home / ".grok" / "auth.json").touch(mode=0o600)
    workspace = SCRATCH / "workspace"
    workspace.mkdir()
    spool = SCRATCH / "activity"
    spool.mkdir(mode=0o700)
    install_agent_hooks(
        home / ".grok" / "hooks" / "remote-agents.json", provider="grok", activity_directory=spool
    )
    session = str(SessionId.new())
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TERM": "xterm-256color",
        "GROK_CLAUDE_HOOKS_ENABLED": "0",
        "REMOTE_AGENTS_SESSION_ID": session,
    }
    jail = (
        f"/usr/bin/bwrap --dev-bind / / --ro-bind {OWNER_AUTH} {home}/.grok/auth.json "
        f"--chdir {workspace} -- {GROK}"
    )
    envs = " ".join(f"{k}={v}" for k, v in env.items())
    try:
        # 1. A plain launch, as production starts `cursor-agent`: no --session-id.
        tmux("new-session", "-d", "-s", "a", "-x", "100", "-y", "30", "-c", str(workspace),
             f"env -i {envs} {jail}")  # fmt: skip
        if screen_has("=a:", ("Do you trust",), 20):
            tmux("send-keys", "-t", "=a:", "y")
        ready = screen_has("=a:", ("❯",), 30)
        print("launch: composer", "seen" if ready else "NOT seen")
        time.sleep(2.0)
        mark = FileConversationMarks(spool).latest(session)
        records = sorted(p.name for p in (home / ".grok/agent-host/sessions").iterdir())
        print("mark recorded:", mark is not None)
        print("grok session records:", len(records))
        print("mark == the one record's directory name:", records == [mark])
        held = GrokConversations(home, alias_is_grok=lambda: True)
        print("holds(mark, workspace):", held.holds(mark or "", workspace))
        # 2. The server is lost; the restart pass would launch `--resume <mark>`.
        tmux("kill-session", "-t", "=a:")
        time.sleep(1.0)
        tmux("new-session", "-d", "-s", "b", "-x", "100", "-y", "30", "-c", str(workspace),
             f"env -i {envs} {jail} --resume {mark}")  # fmt: skip
        seen = screen_has("=b:", ("Resume session", "No session found", "❯"), 30)
        print("resume: first screen word:", seen)
        time.sleep(2.0)
        screen = tmux("capture-pane", "-p", "-t", "=b:")
        print("resume: picker shown:", "Resume session" in screen)
        print("resume: workspace name on screen:", workspace.name in screen)
        records = sorted(p.name for p in (home / ".grok/agent-host/sessions").iterdir())
        print("records after resume:", len(records), "same id:", records == [mark])
        print("latest mark after resume == first mark:",
              FileConversationMarks(spool).latest(session) == mark)  # fmt: skip
    finally:
        for name in ("a", "b"):
            tmux("kill-session", "-t", f"={name}:")
    print("owner login unchanged:", stat() == before)
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
