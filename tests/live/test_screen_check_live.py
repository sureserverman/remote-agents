"""Opt-in: the screen check reads PASS for the agents installed on this host.

Starts the real `codex`, `claude`, `opencode` and `pi` in a throwaway home with a dummy key or none,
types a draft and pastes a `!` line, and presses no `Enter`: no turn runs, no quota is spent,
and no login is read. Legacy Cursor is not checked: it needs a login (OD-1). The `cursor-agent`
alias that runs Grok Build is checked over Grok's signed-out screens (BL-155).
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
    Path.home() / ".pi" / "agent" / "auth.json",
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


@pytest.mark.parametrize("profile", ["codex", "claude", "opencode", "pi"])
def test_the_installed_agent_reads_pass(profile, tmp_path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: Linux only; on macOS Claude queries the Keychain (DEC-155)")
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


def test_pi_reads_pass_under_a_folder_that_holds_skills(tmp_path) -> None:
    """As in the service's own folder: under the real home, whose `.agents/skills` Pi asks to
    trust once the home it is given is another."""
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: Linux only (DEC-155)")
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("BLOCKED: pi is not installed")
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == "pi"]
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    before = _owner()
    result = TmuxScreenChecker(tmp_path / "checks").check(descriptor, Path(executable), "0")
    assert _owner() == before, "the check changed the owner's sessions or a login file"
    assert result.outcome is ScreenCheckOutcome.PASS, result
    assert not any((tmp_path / "checks").glob("run-*"))


def test_pi_s_recipe_over_another_program_reads_fail(tmp_path) -> None:
    """What the owner is told of when a new Pi draws a screen no pattern reads."""
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: Linux only (DEC-155)")
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == "pi"]
    other = tmp_path / "pi"
    other.write_text("#!/bin/sh\necho 'another program'\nexec sleep 60\n", encoding="utf-8")
    other.chmod(0o700)
    checker = TmuxScreenChecker(tmp_path / "checks", idle_seconds=2)
    result = checker.check(descriptor, other, "9.9.9")
    assert (result.outcome, result.step) == (ScreenCheckOutcome.FAIL, "idle"), result
    assert "another program" in (result.captures / "idle.txt").read_text(encoding="utf-8")


def test_the_cursor_alias_reads_pass_as_grok(tmp_path) -> None:
    """The pass's own reading of the installed alias, then the real check."""
    from remote_agents.application.screen_checks import unchecked_reason

    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: Linux only; on macOS Claude queries the Keychain (DEC-155)")
    executable = shutil.which("cursor-agent")
    if executable is None:
        pytest.skip("BLOCKED: cursor-agent is not installed")
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent"]
    found = installed_agents(lambda name: Path(executable) if name == "cursor-agent" else None)
    if "cursor-agent" not in found:
        # macOS over SSH: its `--version` stops at a locked login keychain, so the pass leaves
        # it out as it would any agent whose version cannot be read.
        pytest.skip("BLOCKED: cursor-agent printed no version")
    agent = found["cursor-agent"]
    unchecked = unchecked_reason(descriptor, agent)
    if unchecked is not None:
        pytest.skip(f"BLOCKED: the alias runs {agent.version_line!r}: {unchecked}")
    grok_login = Path.home() / ".grok" / "auth.json"

    def login() -> tuple[int, int] | None:
        return (
            (grok_login.stat().st_size, grok_login.stat().st_mtime_ns)
            if grok_login.exists()
            else None
        )

    before, login_before = _owner(), login()
    result = TmuxScreenChecker(tmp_path).check(descriptor, agent.executable, agent.version)
    assert _owner() == before, "the check changed the owner's sessions or a login file"
    assert login() == login_before, "the check changed the owner's Grok login"
    kept = (
        ""
        if result.captures is None
        else "\n".join(
            f"--- {path.name}\n{path.read_text()}" for path in sorted(result.captures.glob("*.txt"))
        )
    )
    assert descriptor.program.label == "Grok Build"
    assert result.outcome is ScreenCheckOutcome.PASS, f"{result}\n{kept}"
    assert not any(tmp_path.glob("run-*"))
