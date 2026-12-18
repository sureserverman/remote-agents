"""The owner's live OpenCode pane reads IDLE once its turn is over, whatever plugins draw.

Read only: it captures the pane, as `pane_idle` does (styled, with its title), and never types.
The panes are found by their process on the service's `remote-agents` socket, never by a session
name (a bare target can reach another pane). It waits up to 20 minutes for one of them to
end its turn, and skips when no OpenCode pane runs.
"""

from __future__ import annotations

import os
import subprocess
import time

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import PaneState, classify

pytestmark = pytest.mark.live_acceptance

_SOCKET = "remote-agents"
_WAIT = 20 * 60


def _tmux(*arguments: str) -> str:
    return subprocess.run(
        ["tmux", "-L", _SOCKET, *arguments], capture_output=True, text=True, check=True
    ).stdout


def _opencode_panes() -> list[str]:
    listing = _tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_current_command}")
    return [line.split()[0] for line in listing.splitlines() if line.split()[1:] == ["opencode"]]


def test_the_live_opencode_pane_reads_idle_once_its_turn_is_over() -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    try:
        panes = _opencode_panes()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("BLOCKED: no tmux server on the remote-agents socket")
    if not panes:
        pytest.skip("BLOCKED: no OpenCode pane is running")
    descriptor = next(d for d in provider_descriptors() if str(d.profile_id) == "opencode")
    # Every OpenCode pane, until one reads IDLE: the first may be legitimately mid-turn.
    seen: dict[str, list[PaneState]] = {pane: [] for pane in panes}
    deadline = time.monotonic() + _WAIT
    while True:
        for pane in panes:
            capture = _tmux("capture-pane", "-p", "-e", "-t", pane)
            title = _tmux("display", "-p", "-t", pane, "#{pane_title}").rstrip("\n")
            seen[pane].append(classify(capture, descriptor, title))
        if any(states[-1] is PaneState.IDLE for states in seen.values()):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(5)
    # Before 0.85.1 an idle pane under a footer plugin read UNKNOWN, and this never ended IDLE.
    assert any(states[-1] is PaneState.IDLE for states in seen.values()), seen
