"""Opt-in qualification of the remaining interactive profiles without a task prompt."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from cursor_generation import RUNS_GROK, cursor_agent_runs_grok, legacy_cursor
from owned_sockets import owned_socket

from remote_agents.adapters.agents.registry import profile_trust_dialogs
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.domain.models import ProjectId, SessionId
from remote_agents.domain.profiles import closed_profiles


@pytest.mark.live_profile
@pytest.mark.parametrize("profile_id", ("codex", "opencode", "cursor-agent"))
async def test_other_profile_live_lifecycle(
    tmp_path: Path, request: pytest.FixtureRequest, profile_id: str
) -> None:
    selected = request.config.getoption("profile")
    if profile_id not in selected:
        pytest.skip("profile was not selected")
    project_value = os.environ.get("REMOTE_AGENTS_LIVE_PROJECT")
    if project_value is None:
        pytest.skip("BLOCKED: trusted_project_not_configured")
    project_path = Path(project_value).resolve(strict=True)
    if not project_path.is_dir():
        pytest.skip("BLOCKED: trusted_project_missing")
    definition = next(
        profile for profile in closed_profiles() if str(profile.profile_id) == profile_id
    )
    executable = shutil.which(definition.executable)
    if executable is None:
        pytest.skip("BLOCKED: executable_missing")
    if profile_id == "cursor-agent" and cursor_agent_runs_grok():
        # No generation lookup is composed here, so the terminal would use legacy Cursor's
        # controls on a Grok pane.
        pytest.skip(RUNS_GROK)
    session_id = SessionId.new()
    project_id = ProjectId("qualification")
    version = None
    if profile_id == "opencode":
        version = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=30, check=True
        ).stdout.strip()
    profile = build_launch_profile(
        definition,
        Path(executable),
        session_id,
        {
            key: os.environ[key]
            for key in ("HOME", "LANG", "LC_ALL", "PATH", "TERM")
            if key in os.environ
        },
        version=version,
    )
    if version is not None and version.startswith("opencode v2."):
        # Without it OpenCode 2 joins, or starts, the owner's own shared service.
        assert "--standalone" in profile.argv
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "intents")
    terminal = TmuxTerminal(
        gateway,
        {project_id: project_path},
        {definition.profile_id: profile},
        startup_timeout=15,
        trust_dialogs=profile_trust_dialogs(),
        generation_of=legacy_cursor,
    )
    try:
        launched = await terminal.launch(session_id, project_id, definition.profile_id)
        assert launched.live, launched.detail
        assert (await terminal.inspect(session_id)).live

        stopped = await terminal.graceful_stop(session_id, definition.profile_id)
        assert stopped.preserved, stopped.detail
        await terminal.cleanup(session_id)
        assert await terminal.inspect(session_id) is None
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass
