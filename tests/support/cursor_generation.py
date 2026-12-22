"""The program a `cursor-agent` pane was verified to run, for tests that compose a terminal."""

from __future__ import annotations

import shutil
import subprocess


def cursor_agent_runs_grok() -> bool:
    """Whether `cursor-agent` on PATH is Grok Build (`grok 2.0.15 (…)`), the one program the
    profile drives. False when it is missing or says nothing."""
    executable = shutil.which("cursor-agent")
    if executable is None:
        return False
    found = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, timeout=30, check=False
    )
    return found.stdout.strip().lower().startswith("grok")


async def runs_grok(_session_id) -> object:
    """A `generation_of` lookup saying every `cursor-agent` pane was verified to run Grok.

    A terminal composed with no lookup leaves such a pane unverified and types nothing into
    it (BL-151), so a test that drives Grok's screens says so.
    """
    from remote_agents.adapters.agents.cursor.generation import GROK

    return GROK
