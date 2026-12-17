"""Opt-in: the screen check reads PASS for the agents installed on this host.

Starts the real `codex`, `claude` and `opencode` in a throwaway home with a dummy key or none,
types a draft and pastes a `!` line, and presses no `Enter`: no turn runs, no quota is spent,
and no login is read. Cursor is not checked: it needs a login (OD-1).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.screen_check import TmuxScreenChecker, installed_agents
from remote_agents.ports.screen_check import ScreenCheckOutcome

pytestmark = pytest.mark.live_acceptance

#: The owner's real logins (not `~/.claude.json`, which any running Claude Code rewrites).
_LOGINS = (
    Path.home() / ".codex" / "auth.json",
    Path.home() / ".claude" / ".credentials.json",
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
)


def _owner() -> tuple[str, dict[Path, int | None]]:
    """The owner's managed sessions and their login files' mtimes."""
    sessions = subprocess.run(
        ["tmux", "-L", "remote-agents", "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        timeout=5,
        env={key: value for key, value in os.environ.items() if key != "TMUX"},
    ).stdout
    return sessions, {p: p.stat().st_mtime_ns if p.exists() else None for p in _LOGINS}


@pytest.mark.parametrize("profile", ["codex", "claude", "opencode"])
def test_the_installed_agent_reads_pass(profile, tmp_path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: the check is measured on Linux only (BL-150)")
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == profile]
    executable = shutil.which(profile)
    if executable is None:
        pytest.skip(f"BLOCKED: {profile} is not installed")
    if profile == "opencode":
        # Off the owner's shared service, whose port is the machine's.
        assert "--standalone" in descriptor.screen_check.arguments
    before = _owner()
    agent = installed_agents(lambda name: Path(executable) if name == profile else None)[profile]
    result = TmuxScreenChecker(tmp_path).check(descriptor, agent.executable, agent.version)
    assert _owner() == before, "the check changed the owner's sessions or a login file"
    kept = (
        ""
        if result.captures is None
        else "\n".join(
            f"--- {path.name}\n{path.read_text()}" for path in sorted(result.captures.glob("*.txt"))
        )
    )
    assert result.outcome is ScreenCheckOutcome.PASS, f"{result}\n{kept}"
    assert not any(tmp_path.glob("run-*"))
