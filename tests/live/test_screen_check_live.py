"""Opt-in: the screen check reads PASS for the agents installed on this host.

Starts the real `codex`, `claude` and `opencode` in a throwaway home with a dummy key or none,
types a draft and pastes a `!` line, and presses no `Enter`: no turn runs, no quota is spent,
and no login is read. Cursor is not checked: it needs a login (OD-1).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.screen_check import TmuxScreenChecker
from remote_agents.ports.screen_check import ScreenCheckOutcome

pytestmark = pytest.mark.live_acceptance


@pytest.mark.parametrize("profile", ["codex", "claude", "opencode"])
def test_the_installed_agent_reads_pass(profile, tmp_path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == profile]
    executable = shutil.which(profile)
    if executable is None:
        pytest.skip(f"BLOCKED: {profile} is not installed")
    result = TmuxScreenChecker(tmp_path).check(descriptor, Path(executable), "live")
    kept = (
        ""
        if result.captures is None
        else "\n".join(
            f"--- {path.name}\n{path.read_text()}" for path in sorted(result.captures.glob("*.txt"))
        )
    )
    assert result.outcome is ScreenCheckOutcome.PASS, f"{result}\n{kept}"
    assert not any(tmp_path.glob("run-*"))
