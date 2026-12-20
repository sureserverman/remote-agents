"""Which program the owner's `cursor-agent` alias runs, for live tests written for one of them.

Since the Grok switch (remote-agents 0.80.0, `cursor-agent update --channel grok`) the alias
may run Grok Build. A live test that drives legacy Cursor's screens or keys (its `/quit`
menu, its `Workspace Trust Required` dialog, its `.cursor` hook and trust files) then meets
Grok's screens instead, and fails on a host that is working as intended.
"""

from __future__ import annotations

import shutil
import subprocess

#: The skip a legacy-Cursor live test gives when the alias runs Grok Build.
RUNS_GROK = "BLOCKED: cursor-agent runs Grok Build; this check is for legacy Cursor"


def cursor_agent_runs_grok() -> bool:
    """Whether `cursor-agent` on PATH is Grok Build (`grok 2.0.15 (…)`), not legacy Cursor
    (`2026.12.04-3564be9`). False when it is missing or says nothing."""
    executable = shutil.which("cursor-agent")
    if executable is None:
        return False
    found = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, timeout=30, check=False
    )
    return found.stdout.strip().lower().startswith("grok")


async def legacy_cursor(_session_id) -> object:
    """A `generation_of` lookup saying every `cursor-agent` pane runs legacy Cursor.

    A terminal composed with no lookup leaves such a pane unverified and types nothing into
    it (BL-151), so a test that drives legacy Cursor's screens says which program it drives.
    """
    from remote_agents.adapters.agents.cursor.generation import CURSOR

    return CURSOR
