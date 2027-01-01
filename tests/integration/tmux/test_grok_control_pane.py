"""A panel-driven host switch started in a temporary Grok pane on a real tmux server.

The program is a stand-in that draws the measured Grok screens and answers only the panel's
own keys. The temporary server is the product's own socket name, owned by this test run, so
the test also proves the pane is a window of its own and leaves no server behind.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from owned_sockets import owned_socket

from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.tmux.control_pane import (
    PanelControlPane,
    TemporaryControlPane,
    TemporaryPaneSettings,
    _runs_program,
)
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import HostConnection, RemoteControlState

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "grok_migration"
_PROFILE = ProfileId("cursor-agent")

_FAKE_GROK = """\
import os, sys, termios, time, tty
from pathlib import Path

fixtures = Path(os.environ["FAKE_FIXTURES"])
keys_log = Path(os.environ["FAKE_KEYS_LOG"])
mode = os.environ.get("FAKE_MODE", "panel")


def show(name: str) -> None:
    sys.stdout.write("\\x1b[2J\\x1b[H")
    text = (fixtures / name).read_text(encoding="utf-8").rstrip("\\n")
    sys.stdout.write(text.replace("\\n", "\\r\\n"))
    sys.stdout.flush()


fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
try:
    if mode == "silent":
        while True:
            time.sleep(1)
    if mode == "trust":
        show("remote_trust_120.txt")
        while True:
            time.sleep(1)
    if mode == "signed_out":
        show("throwaway_home/signed_out_idle.txt")
        while True:
            time.sleep(1)
    show("signed_in_idle_100.txt")
    state = "idle"
    buf = ""
    while True:
        raw = os.read(fd, 1)
        if not raw:
            break
        with keys_log.open("ab") as log:
            log.write(raw)
        char = raw.decode("utf-8", "ignore")
        if state == "idle":
            if char in "\\r\\n":
                if buf == "/remote":
                    show("remote_off_120.txt")
                    state = "panel_off"
                buf = ""
            elif char == "\\x1b":
                buf = ""
            else:
                buf += char
                if buf == "/remote":
                    show("remote_menu_120.txt")
                    state = "menu"
        elif state == "menu":
            if char in "\\r\\n":
                show("remote_off_120.txt")
                state = "panel_off"
                buf = ""
            elif char == "\\x1b":
                show("signed_in_idle_100.txt")
                state = "idle"
                buf = ""
        elif state == "panel_off":
            if char in "\\r\\n":
                show("remote_connected_120.txt")
                state = "panel_connected"
            elif char == "\\x1b":
                show("signed_in_idle_100.txt")
                state = "idle"
        elif state == "panel_connected":
            if char == "x":
                show("remote_remove_confirm_120.txt")
                state = "confirm"
            elif char in "\\r\\n":
                show("remote_paused_120.txt")
                state = "paused"
            elif char == "\\x1b":
                show("signed_in_idle_100.txt")
                state = "idle"
        elif state == "confirm":
            if char in "\\r\\n":
                show("remote_off_after_remove_120.txt")
                state = "panel_off"
            elif char == "\\x1b":
                show("remote_connected_120.txt")
                state = "panel_connected"
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
"""


def _descriptor():
    return next(d for d in provider_descriptors() if d.profile_id == _PROFILE)


def _terminal(socket: str) -> TmuxTerminal:
    gateway = TmuxGateway(socket, AsyncTmuxRunner())
    return TmuxTerminal(
        gateway,
        {},
        {},
        startup_timeout=1,
        composers=profile_composers(),
        trust_dialogs=profile_trust_dialogs(),
    )


async def _always_verified(_pid: int) -> bool:
    return True


def _pane(
    tmp_path: Path,
    *,
    mode: str = "panel",
    verify=None,
    production_verify: bool = False,
    ready_seconds: float = 10.0,
    descriptor=None,
):
    script = tmp_path / "fake_grok.py"
    script.write_text(_FAKE_GROK, encoding="utf-8")
    keys_log = tmp_path / "keys.bin"
    home = tmp_path / "home"
    home.mkdir()
    managed = owned_socket("managed")
    control_socket = owned_socket("control")
    environment = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", os.defpath),
        "TERM": "xterm-256color",
        "FAKE_FIXTURES": str(_FIXTURES),
        "FAKE_KEYS_LOG": str(keys_log),
        "FAKE_MODE": mode,
    }
    settings = TemporaryPaneSettings(
        socket_name=control_socket,
        working_directory=tmp_path / "state" / "remote-control" / "cursor-agent",
        argv=(sys.executable, str(script)),
        environment=environment,
        verify=None if production_verify else (_always_verified if verify is None else verify),
        ready_seconds=ready_seconds,
    )
    descriptor = _descriptor() if descriptor is None else descriptor
    pane = PanelControlPane(
        terminal=_terminal(managed),
        profile_id=_PROFILE,
        descriptor=descriptor,
        temporary=settings,
    )
    return pane, control_socket, keys_log, managed, settings.working_directory


def _session_exists(socket: str) -> bool:
    completed = subprocess.run(
        ("tmux", "-L", socket, "has-session", "-t", "=control"),
        capture_output=True,
        timeout=5,
    )
    return completed.returncode == 0


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_no_idle_session_starts_one_pane_switches_and_closes_it(tmp_path: Path) -> None:
    pane, control_socket, keys_log, managed, folder = _pane(tmp_path)
    control = GrokRemoteControl(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert folder.is_dir(), "one fixed folder under the state directory"
    assert not _session_exists(control_socket), "the temporary pane was closed"
    keys = keys_log.read_bytes()
    assert b"/remote" in keys
    assert keys.count(b"\r") == 2, "menu Enter and the switch Enter"
    assert b"\x1b" in keys, "the panel was closed with Escape"
    # No prompt was typed: every byte is one of the panel's own keys, and F2 is not among them.
    assert set(keys) <= set(b"/remote\rx\x1b")
    from remote_agents.adapters.tmux.gateway import TmuxInventory

    inventory = await TmuxGateway(managed, AsyncTmuxRunner()).inventory()
    assert inventory == TmuxInventory((), ()), "the temporary pane is no managed session"


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_a_trust_screen_is_reported_answered_by_nothing_and_closed(tmp_path: Path) -> None:
    pane, control_socket, keys_log, _managed, folder = _pane(tmp_path, mode="trust")
    control = GrokRemoteControl(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "trust" in (status.reason or "").lower()
    assert str(folder) in (status.reason or ""), "the closed pane names the folder to trust"
    assert "closed" in (status.reason or "").lower()
    assert not keys_log.exists() or keys_log.read_bytes() == b""
    assert not _session_exists(control_socket)
    assert folder.is_dir()


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_a_signed_out_screen_is_reported_and_closed(tmp_path: Path) -> None:
    pane, control_socket, keys_log, _managed, _folder = _pane(tmp_path, mode="signed_out")
    control = GrokRemoteControl(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "signed out" in (status.reason or "")
    assert not keys_log.exists() or keys_log.read_bytes() == b""
    assert not _session_exists(control_socket)


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_a_failed_reading_leaves_no_temporary_pane_running(tmp_path: Path) -> None:
    async def refuse(_pid: int) -> bool:
        return False

    pane, control_socket, _keys_log, _managed, _folder = _pane(
        tmp_path, verify=refuse, ready_seconds=0.5
    )
    control = GrokRemoteControl(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert not _session_exists(control_socket), "a failed reading must leave no pane running"


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_a_descriptor_with_no_program_fails_closed_before_any_key(tmp_path: Path) -> None:
    pane, control_socket, keys_log, _managed, _folder = _pane(
        tmp_path,
        production_verify=True,
        ready_seconds=0.3,
        descriptor=replace(_descriptor(), program=None),
    )
    control = GrokRemoteControl(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert not keys_log.exists() or keys_log.read_bytes() == b""
    assert not _session_exists(control_socket)


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_cancelling_startup_leaves_no_temporary_pane_running(tmp_path: Path) -> None:
    pane, control_socket, _keys_log, _managed, _folder = _pane(
        tmp_path, mode="silent", ready_seconds=10.0
    )

    async def open_temporary():
        async with pane.temporary_session() as opened:
            return opened

    task = asyncio.create_task(open_temporary())
    await asyncio.sleep(0.25)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not _session_exists(control_socket), "a cancelled start must close its tmux server"


@pytest.mark.skipif(not Path("/usr/bin/env").exists(), reason="needs /usr/bin/env")
async def test_a_pane_left_by_a_killed_service_is_ended_by_the_next_one(tmp_path: Path) -> None:
    """BL-209: a service killed during a press closes nothing, and its pane runs on."""
    pane, control_socket, _keys_log, _managed, _folder = _pane(tmp_path)
    left = TemporaryControlPane(pane._temporary, _descriptor())
    assert await left.start()
    pid = left._pid
    assert pid is not None and _session_exists(control_socket)

    control = GrokRemoteControl()
    control.bind_pane(pane, lock=tmp_path / "remote.lock")
    assert await control.end_leftover() is True

    assert not _session_exists(control_socket) and not left._socket_path.exists()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert await control.end_leftover() is False, "nothing is left to end"


@pytest.mark.skipif(not Path("/proc/self/exe").exists(), reason="the process verifier reads /proc")
def test_the_process_verifier_accepts_only_the_declared_program_version() -> None:
    assert _runs_program(os.getpid(), r"Python \d+")
    assert not _runs_program(os.getpid(), r"grok \d+")
