"""Opt-in: the default in `config.toml` decides whether the real Antigravity starts connected.

It connects one session in a throwaway folder and spends one short turn, a relayed message. The
launch with the default off and the resume after it was turned off spend none. A connected screen
holds the computer's name and a link that opens the session, so no assertion here shows a screen.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest
from agy_drill import share_left
from agy_terminal import AGY, PROJECT, agy_drill

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.composer import PaneState, classify
from remote_agents.application.commands import (
    AnswerTrustCommand,
    GracefulStopCommand,
    LaunchCommand,
    ResumeCommand,
)
from remote_agents.application.services import SessionService
from remote_agents.composition.limits_source import ConfigRemoteControlDefault
from remote_agents.domain.models import SessionState
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.terminal import PromptOutcome

pytestmark = pytest.mark.live_acceptance

FLAG = "--remote-control"
CONNECTED = "Remote control on for this session."


def _daemon() -> str:
    asked = ("systemctl", "--user", "is-active", "antigravity-cli-daemon.service")
    return subprocess.run(asked, capture_output=True, text=True, timeout=10).stdout.strip()


def _argv(project: Path) -> list[str]:
    """What the one session in `project` really runs with, as the kernel holds it."""
    found = []
    for process in Path("/proc").iterdir():
        try:
            if not process.name.isdigit() or (process / "cwd").readlink() != project:
                continue
            argv = (process / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
        except OSError:
            continue
        if Path(argv[0]).name == "agy" and "--no-server" in argv:
            found.append(argv)
    assert len(found) == 1, f"{len(found)} sessions run in the folder"
    return found[0]


async def test_the_default_in_the_file_connects_a_session_or_does_not(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_AGY_CONNECT") != "1":
        pytest.skip(
            "BLOCKED: REMOTE_AGENTS_LIVE_AGY_CONNECT is not enabled: it connects a session to the "
            "signed-in account and spends a turn"
        )
    (agy,) = [d for d in provider_descriptors() if d.profile_id == AGY]
    assert agy.remote_control_default is not None
    config = tmp_path / "config.toml"
    config.write_text("[limits]\n")
    default = ConfigRemoteControlDefault(config, agy.remote_control_default.config_key)
    connection = open_database(tmp_path / "sessions.sqlite3")

    async with agy_drill(tmp_path) as drill:
        service = SessionService(
            SQLiteSessionStore(connection),
            drill.terminal,
            remote_control_defaults={AGY: default},
            # Without it a resume is refused: its folder is accepted only as the project's own.
            project_paths={PROJECT: drill.project},
        )

        async def rows_of(session_id) -> list[str]:
            plain = await drill.gateway.capture(session_id)
            return [row.strip().removeprefix("⎿").strip() for row in plain.splitlines()]

        async def ready(session_id, *words: str) -> bool:
            """Idle, with each of `words` on a row, within a minute."""
            for _ in range(300):
                shown = await drill.gateway.capture(session_id, styled=True)
                rows = await rows_of(session_id)
                if classify(shown, agy) is PaneState.IDLE and all(word in rows for word in words):
                    return True
                await asyncio.sleep(0.2)
            return False

        async def started(outcome) -> None:
            assert outcome.refusal is None
            if outcome.record.state is SessionState.UNTRUSTED:
                session_id = outcome.record.session_id
                answered = await service.answer_trust(AnswerTrustCommand(session_id, "trust"))
                assert answered.pressed

        async def stop(session_id) -> None:
            # As a surface does before it draws a session: only so is an answered trust noticed.
            await service.refresh_readiness()
            assert (await service.graceful_stop(GracefulStopCommand(session_id, AGY))).preserved

        assert _daemon() == "inactive"
        before = share_left()

        ordinary = await service.launch(LaunchCommand(PROJECT, AGY, "ordinary"))
        await started(ordinary)
        assert await ready(ordinary.record.session_id)
        assert not ordinary.remote_control and FLAG not in _argv(drill.project)
        await stop(ordinary.record.session_id)

        await default.write(RemoteControlDefault.ON)
        connected = await service.launch(LaunchCommand(PROJECT, AGY, "connected"))
        await started(connected)
        session_id = connected.record.session_id
        assert await ready(session_id, CONNECTED), "it never drew the connected screen, idle"
        assert connected.remote_control and _argv(drill.project)[-1] == FLAG

        sent = await drill.terminal.send_prompt(session_id, "Reply with only the word fine")
        assert sent.outcome is PromptOutcome.SENT
        assert await ready(session_id, "fine"), "the relayed message got no answer"
        await stop(session_id)

        await default.write(RemoteControlDefault.OFF)
        (kept,) = await drill.history()
        resumed = await service.resume(ResumeCommand(PROJECT, AGY, kept, "resumed"))
        assert resumed.created and resumed.record.state is SessionState.RUNNING
        assert await ready(resumed.record.session_id)
        argv = _argv(drill.project)
        assert "--conversation" in argv and FLAG not in argv
        drawn = CONNECTED in await rows_of(resumed.record.session_id)
        assert not drawn, "a conversation that was connected once came back connected"
        await stop(resumed.record.session_id)

        assert _daemon() == "inactive", "a connected session started the daemon"
        print(f"spent {before - share_left():.4f} of the lowest limit")
    connection.close()
