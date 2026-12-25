"""Opt-in: the real daemon goes on and off through the service both surfaces press.

It runs no turn of its own. But a start opens this computer to the owner's account, and resumes each
conversation that a drill left in the middle of a turn, which may run commands and spends quota
(`docs/acceptance-agy-remote-control.md` § Start). So it has an opt-in of its own, which a run of all
live tests does not set, and the limit is read before and after. Nothing the program prints is shown
when an assertion fails: its answer names the owner's account and holds a link that opens this
computer.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import subprocess
import time
from pathlib import Path

import pytest
from agy_drill import share_left
from agy_terminal import AGY, agy_drill

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.application.host_remote_control import (
    HostRemoteControlCommand,
    HostRemoteControlService,
)
from remote_agents.application.reconcile import SessionLocks
from remote_agents.bootstrap import _remote_control_lines
from remote_agents.domain.remote_control import HostConnection, RemoteControlState
from remote_agents.production import ProductionPaths

pytestmark = pytest.mark.live_acceptance

UNIT = "antigravity-cli-daemon.service"


def _unit() -> tuple[str, str]:
    """Whether systemd runs the daemon, and as which process."""
    asked = subprocess.run(
        ["systemctl", "--user", "show", UNIT, "--property=ActiveState,MainPID"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    said = dict(line.split("=", 1) for line in asked.stdout.splitlines())
    return said["ActiveState"], said["MainPID"]


async def _doctor() -> str:
    paths = ProductionPaths.for_home(Path.home())
    return (await asyncio.to_thread(_remote_control_lines, paths))["agy"]


def _stop(lock: Path) -> None:
    """Past the adapter, so that a broken "off" does not leave the computer open, and after a start
    that an interrupted press left running."""
    with lock.open("a") as held:
        for _ in range(200):
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.1)
        subprocess.run(
            ["agy", "remote-control", "stop"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )


class _Store:
    async def claim_idempotency_key(self, _key: str) -> bool:
        return True


async def _usable(drill, session_id, words: str) -> None:
    """Typed words reach the session's box. Nothing is sent, so it costs no turn."""
    for letter in words:
        await drill.gateway.send_keys(session_id, (letter,))
    for _ in range(50):
        if words in await drill.gateway.capture(session_id):
            break
        await asyncio.sleep(0.2)
    else:
        raise AssertionError("the session no longer takes what is typed")
    for _ in words:
        await drill.gateway.send_keys(session_id, ("BSpace",))


async def test_the_switch_turns_the_real_daemon_on_and_off(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_AGY_DAEMON") != "1":
        pytest.skip(
            "BLOCKED: REMOTE_AGENTS_LIVE_AGY_DAEMON is not enabled: it opens this computer "
            "for seconds, and a start resumes conversations that were cut off, which spends the limit"
        )
    # The production lock, so that the bot and the console wait for this one.
    lock = ProductionPaths.for_home(Path.home()).agy_remote_control_lock_path
    descriptors = provider_descriptors(agy_remote_control_lock=lock)
    (agy,) = [d for d in descriptors if d.profile_id == AGY]
    assert agy.remote_control is not None
    host = HostRemoteControlService(agy.remote_control, _Store(), SessionLocks())

    async def press(desired: RemoteControlState) -> HostConnection:
        return (await host.set_state(HostRemoteControlCommand(desired, "live"))).connection

    async def read() -> HostConnection:
        """The state alone: a status shown by a failed assertion would hold the computer's name."""
        return (await host.status()).connection

    async with agy_drill(tmp_path) as drill:
        if await read() is not HostConnection.DISABLED:
            pytest.skip("BLOCKED: the owner has Remote Control on, or it cannot be read")
        assert _unit() == ("inactive", "0") and await _doctor() == "off"
        session_id = await drill.open()
        before = share_left()
        try:
            assert await press(RemoteControlState.ACTIVE) is HostConnection.CONNECTED
            state, process = _unit()
            assert state == "active" and process != "0"
            assert await read() is HostConnection.CONNECTED
            assert await _doctor() == "on"
            await _usable(drill, session_id, "stillhere")

            # `start` on a running daemon restarts it, so the same process means none was run.
            assert await press(RemoteControlState.ACTIVE) is HostConnection.CONNECTED
            assert _unit() == ("active", process)

            assert await press(RemoteControlState.INACTIVE) is HostConnection.DISABLED
            assert _unit() == ("inactive", "0") and await _doctor() == "off"
            assert await read() is HostConnection.DISABLED
            await _usable(drill, session_id, "andnow")
        finally:
            await asyncio.to_thread(_stop, lock)
        assert _unit()[0] == "inactive"
        assert before - share_left() < 0.01, "a start with nothing unfinished spends nothing"
